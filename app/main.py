import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import hmac
import io
import os
import re
import pymupdf
import secrets
import threading
import unicodedata
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from . import ocupacao as ocup
from . import premissas as pm
from . import replanejar as rp
from . import acesso, armacao as arm, autodoc, cadastro as cad, formas as fm, pecas_tab as ptab, pxr_rel as pxr, planejar as pl, plannix, plantas, programacao as pg
from .db import DADOS_EFEMEROS, DATA_DIR, Base, SessionLocal, engine, get_db, migrar
from .models import Acessorio, MovAcessorio, RDFDia, Rejeicao, Apontamento, Auditoria, CadastroPeca, Config, DesenhoAutodoc, Divulgacao, Forma, Perfil, Usuario, Importacao, ItemProg, Obra, Peca, Planta, Premissa, RevisaoProg
from .status import (CORES, LEGENDA, LEGENDA_UNID, atribuir_obra, chave_natural, desenhadas, por_produto, resumo,
                     status_da_obra, status_folha, tipos_da_folha, unidades_da_obra)

BASE = Path(__file__).parent
SENHA = os.getenv("APP_PASSWORD", "")
app = FastAPI(title="PCP Naves")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
tpl = Jinja2Templates(directory=BASE / "templates")
# versão do CSS na URL: a cada deploy com CSS novo o navegador baixa de novo (evita tela quebrada por cache)
VERSAO_CSS = hashlib.md5((BASE / "static" / "app.css").read_bytes()).hexdigest()[:8]
tpl.env.globals.update(lendo_etiquetas=lambda pid: pid in _ocr_em_andamento, CORES={k: v[1] for k, v in CORES.items()}, LEGENDA=LEGENDA, DADOS_EFEMEROS=DADOS_EFEMEROS, VERSAO_CSS=VERSAO_CSS)
tpl.env.filters["pct"] = lambda v: f"{v:.0%}"
tpl.env.filters["num"] = lambda v, d=1: f"{v:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")
tpl.env.filters["qtd"] = lambda v: "" if v is None else (f"{v:.0f}" if float(v).is_integer() else f"{v:.2f}".rstrip("0").replace(".", ","))
tpl.env.filters["dm"] = lambda d: d.strftime("%d/%m") if d else ""
# datas gravadas com datetime.now() estão no fuso do servidor (UTC no Railway): mostra no horário da Bahia
tpl.env.filters["hl"] = lambda d, f="%d/%m %H:%M": d.astimezone(plannix.BAHIA).strftime(f) if d else ""
Base.metadata.create_all(engine)
migrar()
from . import autodoc_robo   # noqa: E402  (robô do Autodoc: agenda própria, 2x por dia)
autodoc_robo.iniciar_agenda()
with SessionLocal() as _db:
    fm.carga_inicial(_db)
    fm.completar(_db)
    pl.completar_prioridades(_db)
    acesso.carga_inicial(_db)
    from . import ficha as _fch
    from .models import Config as _Cfg
    if (_c := _db.get(_Cfg, "complementos_regra")) is None or _c.valor != "por_unidade_v1":   # uma vez, nos dados já gravados
        if _fch.reaplicar_por_unidade(_db) is not None:
            _db.merge(_Cfg(chave="complementos_regra", valor="por_unidade_v1"))
            _db.commit()


def conferencia_alerta() -> str:
    """Aviso em todas as telas se a última conferência automática achou peça diferente do Plannix."""
    from . import conferencia as cf
    try:
        with SessionLocal() as db:
            c = cf.ultima_automatica(db)
    except Exception:
        return ""
    if not c or not c.get("n"):
        return ""
    return f"{c['n']} peça(s) do app diferentes do Plannix na leitura de {c['quando']}: " + "; ".join(c.get("ex", []))


tpl.env.globals["conferencia_alerta"] = conferencia_alerta
from .ficha import ancora as _ancora_item   # noqa: E402
tpl.env.globals["ancora"] = _ancora_item
def _rot_ac(a) -> str:
    from . import acessorios as ac
    return ac.rotulo(a)


tpl.env.globals["rot_ac"] = _rot_ac


def sync_parado() -> str:
    """Aviso em todas as telas quando o PC da fábrica deixou de mandar o Plannix no horário de trabalho (ele roda de hora
    em hora, 06:05 a 20:00, seg a sáb). Vazio = tudo certo."""
    try:
        with SessionLocal() as db:
            if not _cfg(db, "sync_token"):
                return ""
            contato = max(datetime.fromisoformat(v) for v in (_cfg(db, "sync_contato"), _cfg(db, "pc_contato")) if v)
    except (ValueError, Exception):
        return ""
    agora = datetime.now(plannix.BAHIA).replace(tzinfo=None)
    ini = agora.replace(hour=7, minute=30, second=0, microsecond=0)
    if agora.weekday() == 6 or not (ini <= agora <= agora.replace(hour=21, minute=0)):
        return ""
    ref = max(contato, ini - timedelta(minutes=90)) if contato.date() < agora.date() else contato
    if (agora - ref).total_seconds() <= 80 * 60:
        return ""
    return (f"O notebook da fábrica não se comunica com o app desde {contato:%d/%m %H:%M}. O que foi lançado depois disso ainda não está "
            "no app. Veja se o notebook está ligado, na rede da fábrica e com o usuário logado.")


tpl.env.globals["sync_parado"] = sync_parado


def ultima_base(db: Session) -> str:
    imp = db.scalar(select(Importacao).where(Importacao.tipo != "programacao").order_by(Importacao.criada_em.desc()))
    try:   # o PC da fábrica atualiza de hora em hora: mostra a hora da última mudança que ele mandou
        sync = datetime.fromisoformat(_cfg(db, "sync_mudanca"))
    except ValueError:
        sync = None
    if sync and (not imp or sync.date() >= imp.criada_em.date()):
        return sync.strftime("%d/%m/%Y %H:%M")
    return imp.criada_em.strftime("%d/%m/%Y") if imp else "sem importação"


def _primeira_pagina(niveis: dict) -> str:
    destinos = {"obras": "/", "realizado": "/programacao", "pxr": "/pxr", "planejar": "/planejar", "armacao": "/armacao",
                "formas": "/formas", "importar": "/importar", "usuarios": "/usuarios"}
    return next((destinos[m] for m in destinos if niveis.get(m)), "/conta")


@app.middleware("http")
async def contato_do_pc(request: Request, call_next):
    """Toda chamada aceita do PC da fábrica (Plannix, Autodoc, pranchas) conta como contato, mesmo quando os dados não
    mudaram. Guarda também a hora do relógio do notebook (cabeçalho X-PC-Hora), quando o script manda."""
    resp = await call_next(request)
    if request.url.path.startswith(("/api/plannix", "/api/autodoc", "/api/complementos", "/api/email", "/api/aco", "/api/montagem", "/api/qualidade", "/api/etapas", "/api/estoque", "/api/subformas")) and resp.status_code < 400:
        try:
            with SessionLocal() as db:
                _cfg_grava(db, "pc_contato", datetime.now(plannix.BAHIA).replace(tzinfo=None).isoformat(timespec="seconds"))
                h = request.headers.get("x-pc-hora", "")[:19]
                if h:
                    datetime.fromisoformat(h)
                    _cfg_grava(db, "pc_hora", h)
                db.commit()
        except Exception:
            pass
    return resp


@app.middleware("http")
async def exige_login(request: Request, call_next):
    """Login por usuário e permissão por módulo: GET pede 'ver', gravação pede 'editar'. O servidor recusa mesmo que
    alguém tente gravar por fora da tela."""
    caminho = request.url.path
    request.state.usuario = None
    request.state.niveis = {m: 2 for m in acesso.MODULOS}
    request.state.nivel_pagina = 2
    if not SENHA or caminho.startswith(("/static", "/login", "/saude", "/armador/", "/api/plannix", "/api/autodoc", "/api/complementos", "/api/email", "/api/aco", "/api/montagem", "/api/qualidade", "/api/etapas", "/api/estoque", "/api/subformas")):
        return await call_next(request)
    quer_json = "application/json" in request.headers.get("content-type", "") or request.headers.get("accept", "").startswith("application/json")
    with SessionLocal() as db:
        u = db.get(Usuario, request.session.get("uid")) if request.session.get("uid") else None
        if not u or not u.ativo:
            request.session.clear()
            if quer_json:
                return JSONResponse({"ok": False, "erro": "Sessão expirada. Entre de novo."}, status_code=401)
            return RedirectResponse("/login", status_code=303)
        niveis = {m: acesso.nivel(u, m) for m in acesso.MODULOS}
        request.state.usuario = SimpleNamespace(id=u.id, login=u.login, nome=u.nome or u.login, perfil=u.perfil.nome,
                                                admin=u.perfil.sistema, trocar=u.trocar_senha)
        if not u.ultimo_acesso or (datetime.now() - u.ultimo_acesso).total_seconds() > 300:
            u.ultimo_acesso = datetime.now()
            db.commit()
    request.state.niveis = niveis
    if request.state.usuario.trocar and caminho not in ("/conta", "/sair"):
        return RedirectResponse("/conta", status_code=303)
    mod = acesso.modulo_do_caminho(caminho)
    precisa = 1 if request.method in ("GET", "HEAD") else 2
    if mod:
        request.state.nivel_pagina = niveis[mod]
        if niveis[mod] < precisa:
            if caminho == "/" and request.method == "GET":
                return RedirectResponse(_primeira_pagina(niveis), status_code=303)
            msg = "Seu perfil só pode ver este módulo." if niveis[mod] else "Seu perfil não tem acesso a este módulo."
            if quer_json or request.method != "GET":
                return JSONResponse({"ok": False, "erro": msg}, status_code=403)
            return tpl.TemplateResponse(request, "sem_acesso.html", {"msg": msg, "base": ""}, status_code=403)
    resp = await call_next(request)
    if request.method not in ("GET", "HEAD") and resp.status_code < 400 and caminho not in ("/conta",):
        with SessionLocal() as db:
            db.add(Auditoria(login=request.state.usuario.login, acao=f"{request.method} {caminho}"[:300]))
            db.commit()
    return resp


# a sessão precisa envolver o middleware de login (o último adicionado roda primeiro)
app.add_middleware(SessionMiddleware, secret_key=os.getenv("SECRET_KEY", secrets.token_hex(32)), max_age=60 * 60 * 24 * 30)


@app.get("/saude")
def saude():
    from . import ocr_planta
    return {"ok": True, "ocr": ocr_planta.disponivel()}


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return tpl.TemplateResponse(request, "login.html", {"erro": None})


@app.post("/login")
def login(request: Request, senha: str = Form(...), usuario: str = Form(""), db: Session = Depends(get_db)):
    chave = request.client.host if request.client else "?"
    if acesso.bloqueado(chave):
        return tpl.TemplateResponse(request, "login.html", {"erro": "Muitas tentativas. Espere 15 minutos.", "usuario": usuario}, status_code=429)
    u = acesso.autenticar(db, usuario, senha)
    if not u:
        acesso.falhou(chave)
        return tpl.TemplateResponse(request, "login.html", {"erro": "Usuário ou senha incorretos.", "usuario": usuario}, status_code=401)
    request.session.clear()
    request.session["uid"] = u.id
    u.ultimo_acesso = datetime.now()
    db.commit()
    return RedirectResponse("/conta" if u.trocar_senha else "/", status_code=303)


@app.get("/sair")
def sair(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


def _ocultas(db: Session) -> set[str]:
    """Nomes das obras/etapas desmarcadas em "Escolher obras e etapas": somem de todos os módulos."""
    return {o.nome for o in db.scalars(select(Obra).where(Obra.ativa.is_(False)))}


@app.get("/obras/escolher", response_class=HTMLResponse)
def obras_escolher(request: Request, db: Session = Depends(get_db)):
    """Quais obras e etapas aparecem no app (painel, peças, dashboard, planejamento, realizado, PxR e sincronismo)."""
    from sqlalchemy import case, func
    cont = {oid: (n, f) for oid, n, f in db.execute(
        select(Peca.obra_id, func.count(), func.sum(case((Peca.fabricada.is_(True), 1), else_=0))).group_by(Peca.obra_id))}
    grupos: dict = {}
    for o in db.scalars(select(Obra).order_by(Obra.nome)):
        n, fb = cont.get(o.id, (0, 0))
        base = o.nome.split(" | ")[0]
        grupos.setdefault((o.sigla, base), []).append({"o": o, "n": n, "fab": fb or 0, "falta": n - (fb or 0)})
    gs = sorted(({"sigla": k[0], "nome": k[1], "etapas": v, "falta": sum(e["falta"] for e in v),
                  "ativas": sum(1 for e in v if e["o"].ativa)} for k, v in grupos.items()),
                key=lambda g: (-g["ativas"], -g["falta"], g["nome"]))
    return tpl.TemplateResponse(request, "obras_escolher.html", {"grupos": gs, "base": ultima_base(db)})


@app.post("/obras/escolher")
async def obras_escolher_salvar(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    marcadas = {int(x) for x in form.getlist("obra")}
    n = 0
    for o in db.scalars(select(Obra)):
        if o.ativa != (o.id in marcadas):
            o.ativa = o.id in marcadas
            n += 1
    db.commit()
    _flash(request, f"Obras e etapas salvas: {len(marcadas)} aparecem no app ({n} mudança(s)).")
    return RedirectResponse("/obras/escolher", status_code=303)


@app.get("/", response_class=HTMLResponse)
def painel(request: Request, db: Session = Depends(get_db)):
    todas = db.scalars(select(Obra).order_by(Obra.prioridade.is_(None), Obra.prioridade, Obra.nome)).all()
    obras = [o for o in todas if o.ativa]
    ocultas = [o for o in todas if not o.ativa]
    linhas = []
    for o in obras:
        st = status_da_obra(db, o.id)
        if not st:
            continue
        linhas.append(dict(obra=o, r=resumo(st), plantas=len(o.plantas)))
    return tpl.TemplateResponse(request, "painel.html", {"linhas": linhas, "ocultas": ocultas, "base": ultima_base(db)})


def _cfg(db: Session, chave: str) -> str:
    c = db.get(Config, chave)
    return c.valor if c else ""


def _cfg_grava(db: Session, chave: str, valor: str) -> None:
    c = db.get(Config, chave) or Config(chave=chave)
    c.valor = valor
    db.add(c)


def _conf_auto(db: Session):
    from . import conferencia as cf
    return cf.ultima_automatica(db)


def _sync_status(db: Session) -> dict:
    def dt(v):
        try:
            return datetime.fromisoformat(v)
        except ValueError:
            return None
    contato = max([d for d in (dt(_cfg(db, "sync_contato")), dt(_cfg(db, "pc_contato"))) if d], default=None)
    return {"ativo": bool(_cfg(db, "sync_token")), "contato": contato, "mudanca": dt(_cfg(db, "sync_mudanca")),
            "pc_hora": dt(_cfg(db, "pc_hora")), "atrasado": bool(sync_parado()),
            "duracao": _cfg(db, "sync_duracao"), "erro": _cfg(db, "sync_erro")}


@app.get("/importar", response_class=HTMLResponse)
def importar_form(request: Request, db: Session = Depends(get_db)):
    from . import ficha as fch
    imps = db.scalars(select(Importacao).order_by(Importacao.criada_em.desc()).limit(15)).all()
    u = request.state.usuario
    return tpl.TemplateResponse(request, "importar.html", {"imps": imps, "msg": request.query_params.get("msg"), "erro": request.query_params.get("erro"),
                                                           "sync": _sync_status(db), "admin": (u is None) or u.admin, "ad": _autodoc_status(db), "conf": _conf_auto(db),
        "compl": json.loads(_cfg(db, "complementos_banco") or "null"), "compl_tipos": fch.resumo_tipos(db),
        "aco_b": json.loads(_cfg(db, "aco_banco") or "null"), "mont_b": json.loads(_cfg(db, "montagem_banco") or "null"), "mont_erro": json.loads(_cfg(db, "montagem_erro") or "null"),
        "qual_b": json.loads(_cfg(db, "qualidade_banco") or "null"), "qual_erro": json.loads(_cfg(db, "qualidade_erro") or "null"), "aco_erro": json.loads(_cfg(db, "aco_erro") or "null"),
        "etp_b": json.loads(_cfg(db, "etapas_banco") or "null"), "etp_erro": json.loads(_cfg(db, "etapas_erro") or "null"),
                                                           "base": ultima_base(db)})


def _autodoc_status(db: Session) -> dict:
    def dt(v):
        try:
            return datetime.fromisoformat(v)
        except ValueError:
            return None
    n = db.scalar(select(func.count(DesenhoAutodoc.id))) or 0
    nb = sum(1 for x in db.scalars(select(DesenhoAutodoc).where(DesenhoAutodoc.obsoleto.is_(False))) if x.bloqueado and x.pecas)
    return {"configurado": autodoc_robo.configurado(), "rodando": autodoc_robo.ESTADO["rodando"],
            "agora": autodoc_robo.ESTADO["msg"] if autodoc_robo.ESTADO["rodando"] else "",
            "ultima": dt(_cfg(db, "autodoc_ultima")), "msg": _cfg(db, "autodoc_msg"), "erro": _cfg(db, "autodoc_erro"),
            "tentativa": dt(_cfg(db, "autodoc_tentativa")), "desenhos": n, "bloqueados": nb,
            "horarios": " e ".join(f"{h:02d}:{m:02d}" for h, m in autodoc_robo.HORARIOS)}


@app.post("/autodoc/atualizar")
def autodoc_atualizar(request: Request):
    u = request.state.usuario
    if u is not None and not u.admin:
        return RedirectResponse(f"/importar?erro={quote('Só o administrador dispara o robô do Autodoc.')}", status_code=303)
    if not autodoc_robo.configurado():
        return RedirectResponse(f"/importar?erro={quote('Configure AUTODOC_EMAIL e AUTODOC_SENHA nas variáveis do Railway.')}", status_code=303)
    threading.Thread(target=autodoc_robo.rodar, daemon=True).start()
    return RedirectResponse("/importar#autodoc", status_code=303)


@app.post("/importar/token", response_class=HTMLResponse)
def importar_token(request: Request, db: Session = Depends(get_db)):
    """Gera o token do script de sincronização (mostrado uma vez só; o banco guarda apenas o hash)."""
    u = request.state.usuario
    if u is not None and not u.admin:
        return RedirectResponse(f"/importar?erro={quote('Só o administrador gera o token.')}", status_code=303)
    token = secrets.token_urlsafe(32)
    _cfg_grava(db, "sync_token", hashlib.sha256(token.encode()).hexdigest())
    db.commit()
    imps = db.scalars(select(Importacao).order_by(Importacao.criada_em.desc()).limit(15)).all()
    return tpl.TemplateResponse(request, "importar.html", {"imps": imps, "token_novo": token, "sync": _sync_status(db), "admin": True,
                                                           "ad": _autodoc_status(db)})


@app.post("/importar/aco-frouxo")
async def importar_aco_frouxo(request: Request, db: Session = Depends(get_db)):
    """Peso do aço frouxo por código (kg), vindo de uma exportação do Plannix com a coluna "Peso Aço Frouxo(kg)".
    Só grava esse campo; não mexe em fabricação nem em nada mais."""
    dados = await request.json()
    if not isinstance(dados, dict):
        raise HTTPException(400, "Envie {código: kg} ou {\"sigla|peça\": kg}.")
    n = 0
    if any("|" in str(k) for k in dados):
        # por nome: o peso é do projeto da peça, igual em todas as unidades com o mesmo nome na obra
        for p in db.scalars(select(Peca).join(Obra)):
            v = dados.get(f"{p.obra.sigla}|{p.peca}")
            if isinstance(v, (int, float)) and v > 0 and not p.peso_aco_frouxo:
                p.peso_aco_frouxo = float(v)
                n += 1
    else:
        for p in db.scalars(select(Peca).where(Peca.codigo.in_([str(c) for c in dados]))):
            v = dados.get(p.codigo)
            if isinstance(v, (int, float)) and v > 0:
                p.peso_aco_frouxo = float(v)
                n += 1
    db.commit()
    return {"atualizadas": n, "recebidas": len(dados)}


@app.post("/autodoc/linhas")
async def autodoc_linhas(request: Request, db: Session = Depends(get_db)):
    """Desenhos lidos do Autodoc pelo navegador do usuário logado (mesmo formato do robô). Árvore inteira = completo."""
    dados = await request.json()
    linhas = dados.get("linhas") if isinstance(dados, dict) else None
    if not isinstance(linhas, list) or not linhas:
        raise HTTPException(400, "Envie {linhas: [...]}.")
    r = autodoc.importar_linhas(db, linhas, completo=bool(dados.get("completo")))
    _cfg_grava(db, "autodoc_ultima", datetime.now().isoformat(timespec="seconds"))
    _cfg_grava(db, "autodoc_msg", f"Lido pelo navegador: {len(linhas)} arquivo(s).")
    db.commit()
    return {"ok": True, **r}


@app.get("/autodoc/receber", response_class=HTMLResponse)
def autodoc_receber():
    """Ponte: a aba do Autodoc (logada) abre esta página e manda os desenhos por postMessage."""
    return HTMLResponse(r"""<!doctype html><meta charset="utf-8"><title>Autodoc → PCP Naves</title>
<body style="font:14px sans-serif;padding:24px">Aguardando os desenhos do Autodoc…<script>
window.addEventListener('message', async e => {
  if (!/(^|\.)autodoc\.com\.br$/.test(new URL(e.origin).hostname) || !e.data || !e.data.linhas) return;
  document.body.textContent = 'Gravando ' + e.data.linhas.length + ' arquivos…';
  const r = await fetch('/autodoc/linhas', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(e.data)});
  const j = await r.json();
  document.body.textContent = r.ok ? ('Pronto: ' + JSON.stringify(j)) : ('Erro: ' + JSON.stringify(j));
  e.source.postMessage({resultado: j, ok: r.ok}, e.origin);
});
if (window.opener) window.opener.postMessage({pronto: true}, '*');
</script>""")


@app.post("/api/autodoc")
async def autodoc_automatico(request: Request, db: Session = Depends(get_db)):
    """Recebe o relatório 'Exportar' do Autodoc enviado por automação (mesmo token do Plannix automático)."""
    tok = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    guardado = _cfg(db, "sync_token")
    if not tok or not guardado or not hmac.compare_digest(hashlib.sha256(tok.encode()).hexdigest(), guardado):
        return JSONResponse({"ok": False, "erro": "Token inválido."}, status_code=401)
    conteudo = await request.body()
    if not autodoc.detectar(conteudo):
        return JSONResponse({"ok": False, "erro": "Não é um relatório de arquivos do Autodoc."}, status_code=422)
    return {"ok": True, **autodoc.importar(db, conteudo)}


def _token_valido(request: Request, db: Session) -> bool:
    tok = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    guardado = _cfg(db, "sync_token")
    return bool(tok and guardado and hmac.compare_digest(hashlib.sha256(tok.encode()).hexdigest(), guardado))


@app.get("/api/autodoc/obras")
def api_autodoc_obras(request: Request, db: Session = Depends(get_db)):
    """Para o script do PC da fábrica: siglas das obras ativas (só essas pastas do Autodoc são lidas)."""
    if not _token_valido(request, db):
        return JSONResponse({"ok": False, "erro": "Token inválido."}, status_code=401)
    return {"ok": True, "siglas": sorted({o.sigla for o in db.scalars(select(Obra).where(Obra.ativa.is_(True))) if o.sigla})}


@app.post("/api/autodoc/linhas")
async def api_autodoc_linhas(request: Request, db: Session = Depends(get_db)):
    """Desenhos lidos do Autodoc pelo script do PC da fábrica (gzip + JSON {linhas, completo}). Só chega quando mudou."""
    import gzip
    if not _token_valido(request, db):
        return JSONResponse({"ok": False, "erro": "Token inválido."}, status_code=401)
    corpo = await request.body()
    if request.headers.get("content-encoding", "") == "gzip":
        corpo = gzip.decompress(corpo)
    dados = json.loads(corpo or b"{}")
    linhas = dados.get("linhas") or []
    agora = datetime.now(plannix.BAHIA).replace(tzinfo=None).isoformat(timespec="seconds")
    _cfg_grava(db, "autodoc_ultima", agora)
    if not linhas:
        _cfg_grava(db, "autodoc_msg", "PC da fábrica: sem mudança no Autodoc.")
        db.commit()
        return {"ok": True, "sem_mudanca": True}
    r = autodoc.importar_linhas(db, linhas, completo=False)
    _cfg_grava(db, "autodoc_msg", f"PC da fábrica: {len(linhas)} arquivo(s) lidos; bloqueadas: {', '.join(r.get('bloqueadas', [])[:30])}"[:480])
    _cfg_grava(db, "autodoc_erro", "")
    db.commit()
    return {"ok": True, **r}


@app.get("/api/autodoc/pranchas")
def api_autodoc_pranchas(request: Request, n: int = 30, db: Session = Depends(get_db)):
    """Para o script do PC da fábrica: pranchas (PDF de detalhamento no Autodoc) que o app ainda não leu, novas ou
    com revisão nova. Peças com unidades a fabricar primeiro. O PC baixa e manda uma a uma em /api/autodoc/prancha."""
    if not _token_valido(request, db):
        return JSONResponse({"ok": False, "erro": "Token inválido."}, status_code=401)
    autodoc.limpar_arquivos(db)   # de hora em hora, junto com a fila: o disco do servidor só guarda o que vai ser fabricado
    fila = autodoc.pranchas_para_baixar(db, [], todas=False)
    return {"faltam": len(fila), "pranchas": [{"id": d["id"], "projeto": d["projeto"], "codigo": d["codigo"], "hash": d["hash"]}
                                              for d in fila[:150]]}   # o PC baixa até acabar a lista ou dar 10 min


def _fonte_do_desenho(db: Session, tipo: str, x) -> tuple[int | None, str]:
    """Obra e produto (tipo de peça do Plannix) do desenho: o produto vem da peça com esse nome na obra."""
    nome = x.peca if tipo == "c" else ((x.pecas or [""])[0])
    obra_id = x.obra_id
    prod = db.scalar(select(Peca.produto).where(Peca.obra_id == obra_id, Peca.peca == nome).limit(1)) if obra_id and nome else None
    return obra_id, prod or ""


@app.post("/planejar/enquadrar")
async def planejar_enquadrar(request: Request, db: Session = Depends(get_db)):
    """O PCP escolhe na ampliação o pedaço da prancha que vai no card: só desta prancha ou de todo o tipo na obra."""
    from . import miniaturas as mn
    j = await request.json()
    tipo, oid = str(j.get("mini", "x/0")).split("/", 1)
    x = db.get(CadastroPeca, int(oid)) if tipo == "c" else (db.get(DesenhoAutodoc, int(oid)) if tipo == "d" else None)
    if not x:
        return JSONResponse({"ok": False, "erro": "Desenho não encontrado."}, status_code=404)
    obra_id, produto = _fonte_do_desenho(db, tipo, x)
    enq = json.loads(_cfg(db, "enquadramentos") or "{}")
    k_f, k_t = mn.chave_fonte(tipo, int(oid)), mn.chave_tipo(obra_id, produto)
    esc = j.get("escopo")
    if esc == "limpar":
        enq.pop(k_f, None)
        enq.pop(k_t, None)
    else:
        try:
            r = [min(1.0, max(0.0, float(v))) for v in j.get("rect", [])][:4]
        except (TypeError, ValueError):
            r = []
        if len(r) != 4 or r[2] - r[0] < 0.02 or r[3] - r[1] < 0.02:
            return JSONResponse({"ok": False, "erro": "Enquadramento inválido."}, status_code=400)
        r = [round(v, 3) for v in r]
        if esc == "tipo" and produto:
            enq[k_t] = r
            enq.pop(k_f, None)
        else:
            enq[k_f] = r
    _cfg_grava(db, "enquadramentos", json.dumps(enq))
    db.commit()
    return {"ok": True, "mv": mn.assinatura(mn.enquadramento(enq, tipo, int(oid), obra_id, produto)), "produto": produto}


@app.get("/miniatura/{tipo}/{oid}.webp")
def miniatura(tipo: str, oid: int, t: str = "m", db: Session = Depends(get_db)):
    """Miniatura do desenho da peça: c = prancha do cadastro, d = PDF do Autodoc. t = m (card) ou g (ampliada)."""
    from . import miniaturas as mn
    x = db.get(CadastroPeca, oid) if tipo == "c" else (db.get(DesenhoAutodoc, oid) if tipo == "d" else None)
    if not x or not x.arquivo:
        raise HTTPException(404, "Desenho não guardado no servidor.")
    clip = None
    if t == "p":
        obra_id, produto = _fonte_do_desenho(db, tipo, x)
        clip = mn.enquadramento(json.loads(_cfg(db, "enquadramentos") or "{}"), tipo, oid, obra_id, produto)
    try:
        f = mn.gerar(x.arquivo, t, clip)
    except Exception:
        raise HTTPException(500, "Não consegui gerar a miniatura deste PDF.")
    if not f:
        raise HTTPException(404, "Desenho não guardado no servidor.")
    return FileResponse(f, media_type="image/webp", headers={"Cache-Control": "private, max-age=86400"})


@app.get("/autodoc/desenho/{did}/busca")
def autodoc_desenho_busca(did: int, q: str = "", db: Session = Depends(get_db)):
    """Linhas de texto do PDF do Autodoc que contêm o termo (ex.: SHORE), todas as páginas."""
    import pymupdf
    x = db.get(DesenhoAutodoc, did) or _404()
    caminho = DATA_DIR / x.arquivo if x.arquivo else None
    if not caminho or not caminho.exists():
        raise HTTPException(404, "PDF ainda não baixado do Autodoc.")
    termo = q.strip().upper()[:40]
    out = []
    with pymupdf.open(caminho) as doc:
        for pg in doc:
            for b in pg.get_text("dict")["blocks"]:
                for ln in b.get("lines", []):
                    t = " ".join(s_["text"] for s_ in ln["spans"]).strip()
                    if t and (not termo or termo in t.upper()):
                        out.append(t[:200])
    return {"codigo": x.codigo, "linhas": out[:200]}


@app.get("/autodoc/desenho/{did}/pdf")
def autodoc_desenho_pdf(did: int, db: Session = Depends(get_db)):
    """O PDF da peça (cópia do Autodoc baixada pelo PC da fábrica), aberto direto no navegador."""
    x = db.get(DesenhoAutodoc, did) or _404()
    caminho = DATA_DIR / x.arquivo if x.arquivo else None
    if not caminho or not caminho.exists():
        raise HTTPException(404, "PDF ainda não baixado do Autodoc.")
    nome = re.sub(r"[^\w.\-]+", "_", x.codigo)
    return FileResponse(caminho, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{nome}"'})


@app.post("/api/autodoc/prancha")
async def api_autodoc_prancha(request: Request, id: int, hash: str, db: Session = Depends(get_db)):
    """Recebe o PDF de uma prancha baixado pelo PC da fábrica, lê (lista de material, protensão) e grava o cadastro."""
    import gzip
    if not _token_valido(request, db):
        return JSONResponse({"ok": False, "erro": "Token inválido."}, status_code=401)
    x = db.get(DesenhoAutodoc, id)
    if not x or not x.obra_id:
        return JSONResponse({"ok": False, "erro": "Desenho não encontrado."}, status_code=404)
    corpo = await request.body()
    if request.headers.get("content-encoding", "") == "gzip":
        corpo = gzip.decompress(corpo)
    if not corpo.startswith(b"%PDF"):
        return JSONResponse({"ok": False, "erro": "Não é PDF."}, status_code=400)
    obra = db.get(Obra, x.obra_id)
    pasta = DATA_DIR / "autodoc"
    pasta.mkdir(parents=True, exist_ok=True)
    destino = pasta / f"{x.id}_{secrets.token_hex(3)}.pdf"
    destino.write_bytes(corpo)
    if x.arquivo and x.arquivo != str(destino.relative_to(DATA_DIR)):
        (DATA_DIR / x.arquivo).unlink(missing_ok=True)
    x.arquivo = str(destino.relative_to(DATA_DIR))
    db.commit()
    lote = [(x.codigo, destino)]   # o cadastro lido aponta para o mesmo PDF
    st = {"total": len(lote), "feitos": 0, "msgs": []}
    for nome, caminho in lote:
        try:
            with SessionLocal() as s2:
                cad._uma(s2, obra.id, nome, caminho, st)
        except Exception as e:   # prancha ilegível não trava a fila: marca como lida e segue
            st["msgs"].append(f"{nome}: erro na leitura ({str(e)[:120]})")
    autodoc.marcar_baixada(db, x.id, hash)
    db.commit()
    return {"ok": True, "msgs": st["msgs"][-3:]}


@app.post("/importar/limpar-arquivos")
def importar_limpar(request: Request, db: Session = Depends(get_db)):
    r = autodoc.limpar_arquivos(db)
    return JSONResponse({"ok": True, **r})


@app.post("/importar/reprocessar")
def importar_reprocessar(request: Request, db: Session = Depends(get_db)):
    """Processa de novo o último envio do PC da fábrica (depois de uma correção no app, sem esperar o próximo envio)."""
    u = request.state.usuario
    if u is not None and not u.admin:
        return RedirectResponse(f"/importar?erro={quote('Só o administrador reprocessa.')}", status_code=303)
    arq = DATA_DIR / "importacoes" / "plannix_automatico_ultimo.tsv"
    if not arq.exists():
        return RedirectResponse(f"/importar?erro={quote('Ainda não chegou envio do PC da fábrica.')}", status_code=303)
    imp = plannix.importar_exportacao(db, arq.read_bytes(), "Plannix (automático, reprocessado)")
    _conferir_auto(db, arq.read_bytes())
    r = imp.resumo
    msg = f"Reprocessado: {r['linhas']} linhas, {r.get('removidas', 0)} peças que saíram do Plannix removidas."
    return RedirectResponse(f"/importar?msg={quote(msg)}", status_code=303)


@app.post("/api/complementos")
async def complementos_automatico(request: Request, db: Session = Depends(get_db)):
    """Complementos das peças lidos do banco do Plannix pelo notebook (complementos.sql). Mesmo token do Plannix."""
    import gzip
    from . import ficha as fch
    tok = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    guardado = _cfg(db, "sync_token")
    if not tok or not guardado or not hmac.compare_digest(hashlib.sha256(tok.encode()).hexdigest(), guardado):
        return JSONResponse({"ok": False, "erro": "Token inválido. Gere um novo em Importar dados."}, status_code=401)
    conteudo = await request.body()
    if request.headers.get("content-encoding", "") == "gzip":
        conteudo = gzip.decompress(conteudo)
    try:
        r = fch.importar_banco(db, conteudo)
    except ValueError as e:
        return JSONResponse({"ok": False, "erro": str(e)[:300]}, status_code=400)
    _cfg_grava(db, "complementos_banco", json.dumps({"quando": datetime.now(plannix.BAHIA).strftime("%d/%m/%Y %H:%M"), **r}))
    db.commit()
    return {"ok": True, **r}


@app.post("/api/aco")
async def aco_automatico(request: Request, db: Session = Depends(get_db)):
    """Aço por bitola das peças, lido do banco do Plannix pelo notebook (aco.sql). Mesmo token do Plannix."""
    import gzip
    from . import aco as ac
    if not _token_pc_ok(request, db):
        return JSONResponse({"ok": False, "erro": "Token inválido. Gere um novo em Importar dados."}, status_code=401)
    conteudo = await request.body()
    if request.headers.get("content-encoding", "") == "gzip":
        conteudo = gzip.decompress(conteudo)
    try:
        r = ac.importar(db, conteudo)
    except Exception as e:                       # o erro fica visível em Importar dados (o notebook só vê "500")
        import traceback
        db.rollback()
        det = "".join(traceback.format_exception_only(type(e), e)).strip()[:500]
        _cfg_grava(db, "aco_erro", json.dumps({"quando": datetime.now(plannix.BAHIA).strftime("%d/%m/%Y %H:%M"), "erro": det,
                                               "onde": traceback.format_exc()[-1500:]}, ensure_ascii=False))
        db.commit()
        return JSONResponse({"ok": False, "erro": det}, status_code=400 if isinstance(e, ValueError) else 500)
    _cfg_grava(db, "aco_erro", "")
    _cfg_grava(db, "aco_banco", json.dumps({"quando": datetime.now(plannix.BAHIA).strftime("%d/%m/%Y %H:%M"), **r}, ensure_ascii=False))
    db.commit()
    return {"ok": True, **{k: v for k, v in r.items() if k != "bitolas"}}


def _token_pc_ok(request: Request, db: Session) -> bool:
    tok = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    guardado = _cfg(db, "sync_token")
    return bool(tok and guardado and hmac.compare_digest(hashlib.sha256(tok.encode()).hexdigest(), guardado))


@app.get("/api/email/pendente")
def email_pendente(request: Request, db: Session = Depends(get_db)):
    """O notebook pergunta, a cada rodada e no sábado às 12:00, se há e-mail do planejamento para mandar pelo Outlook."""
    from . import semana as sm
    if not _token_pc_ok(request, db):
        return JSONResponse({"ok": False, "erro": "Token inválido. Gere um novo em Importar dados."}, status_code=401)
    p = sm.pendente(db)
    if not p:
        return _rdf_email_pendente(db)
    m = sm.montar_email(db, tpl.env, p["teste"])
    c = sm.config(db)
    c["aguardando"] = {"id": sm.novo_id(), **p, "assunto": m["assunto"]}
    sm.gravar_config(db, c)
    return {"ok": True, "enviar": True, "id": c["aguardando"]["id"], "para": p["para"], **m}


def _rdf_email_pendente(db: Session) -> dict:
    """RDF fechado com envio pedido: o notebook manda pelo Outlook, com o PDF anexo."""
    import base64
    from . import rdf
    x = rdf.email_pendente(db)
    para = _rdf_email_para(db)
    if not x or not para:
        return {"ok": True, "enviar": False}
    r = x.retrato or {}
    ident = "rdf-" + secrets.token_hex(6)
    e = x.envio or {}
    x.envio = {**e, "aguardando": ident, "tentativas": int(e.get("tentativas") or 0) + 1}
    db.commit()
    html = tpl.env.get_template("rdf_email_arm.html" if x.area == rdf.ARM else "rdf_email.html").render(
        r=r, a=r, oc=x.ocorrencias or {}, fechado_por=x.fechado_por, fech_em=rdf.f_dh(rdf.local(x.fechado_em)))
    nome = rdf.NOMES_AREA.get(x.area, x.area)
    return {"ok": True, "enviar": True, "id": ident, "para": para, "assunto": f"RDF {nome} · {x.dia:%d/%m/%Y} · PCP Naves",
            "html": html, "anexo": base64.b64encode(_rdf_pdf(db, x.dia, x.area)).decode(), "anexo_nome": f"RDF_{x.area}_{x.dia:%d-%m-%Y}.pdf"}


@app.post("/api/email/enviado")
async def email_enviado(request: Request, db: Session = Depends(get_db)):
    import gzip
    from . import semana as sm
    if not _token_pc_ok(request, db):
        return JSONResponse({"ok": False, "erro": "Token inválido."}, status_code=401)
    corpo = await request.body()
    if request.headers.get("content-encoding", "") == "gzip":
        corpo = gzip.decompress(corpo)
    j = json.loads(corpo or b"{}")
    if str(j.get("id") or "").startswith("rdf-"):
        from . import rdf
        if rdf.email_enviado(db, str(j["id"]), bool(j.get("ok")), str(j.get("erro") or "")):
            return {"ok": True}
        return JSONResponse({"ok": False, "erro": "Envio desconhecido."}, status_code=400)
    c = sm.config(db)
    ag = c.get("aguardando") or {}
    if j.get("id") != ag.get("id"):
        return JSONResponse({"ok": False, "erro": "Envio desconhecido."}, status_code=400)
    c["envios"] = (c["envios"] + [{"quando": datetime.now(plannix.BAHIA).strftime("%d/%m/%Y %H:%M"), "semana": ag.get("semana"),
                                   "teste": ag.get("teste"), "para": ag.get("para"), "assunto": ag.get("assunto"),
                                   "ok": bool(j.get("ok")), "erro": str(j.get("erro") or "")[:300]}])[-30:]
    if ag.get("teste") and j.get("ok"):
        c["pedido_teste"] = False
    c.pop("aguardando", None)
    sm.gravar_config(db, c)
    return {"ok": True}


@app.post("/api/plannix")
async def plannix_automatico(request: Request, db: Session = Depends(get_db)):
    """Recebe o 'all data' enviado pelo script que roda no PC da fábrica (lê o SQL Server do Plannix).
    Autenticação por token; envio igual ao anterior só registra o contato, sem reprocessar."""
    import gzip
    tok = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    guardado = _cfg(db, "sync_token")
    if not tok or not guardado or not hmac.compare_digest(hashlib.sha256(tok.encode()).hexdigest(), guardado):
        return JSONResponse({"ok": False, "erro": "Token inválido. Gere um novo em Importar dados."}, status_code=401)
    conteudo = await request.body()
    if request.headers.get("content-encoding", "") == "gzip":
        conteudo = gzip.decompress(conteudo)
    agora = datetime.now(plannix.BAHIA).replace(tzinfo=None).isoformat(timespec="seconds")
    _cfg_grava(db, "sync_contato", agora)
    if not conteudo:
        db.commit()
        return {"ok": True, "sem_mudanca": True}
    h = hashlib.sha256(conteudo).hexdigest()
    if h == _cfg(db, "sync_hash"):
        _cfg_grava(db, "sync_erro", "")
        db.commit()
        return {"ok": True, "sem_mudanca": True}
    t0 = time.monotonic()
    try:
        (DATA_DIR / "importacoes" / "plannix_automatico_ultimo.tsv").write_bytes(conteudo)
        imp = plannix.importar_exportacao(db, conteudo, "Plannix (automático)")
    except ValueError as e:
        db.rollback()
        _cfg_grava(db, "sync_contato", agora)
        _cfg_grava(db, "sync_erro", str(e)[:480])
        db.commit()
        return JSONResponse({"ok": False, "erro": str(e)}, status_code=422)
    _cfg_grava(db, "sync_hash", h)
    _cfg_grava(db, "sync_mudanca", agora)
    _cfg_grava(db, "sync_duracao", f"{time.monotonic() - t0:.0f}")
    _cfg_grava(db, "sync_erro", "")
    db.commit()
    _conferir_auto(db, conteudo)
    return {"ok": True, "tipo": imp.tipo, "resumo": imp.resumo}


def _conferir_auto(db: Session, conteudo: bytes) -> None:
    """Depois de cada leitura automática: o app tem que ficar igual ao arquivo que chegou, peça por peça."""
    from . import conferencia as cf
    try:
        cf.gravar_automatica(db, cf.conferir(db, plannix.ler_exportacao(conteudo)))
    except Exception as e:  # a conferência nunca derruba a importação, mas a falha aparece
        db.rollback()
        cf.gravar_automatica(db, {"quando": datetime.now(plannix.BAHIA).strftime("%d/%m %H:%M"), "por_motivo": {},
                                  "divergencias": [{"obra": "conferência", "peca": "falhou", "codigo": str(e)[:80], "motivo": "falta"}]})


@app.post("/importar/conferir", response_class=HTMLResponse)
async def importar_conferir(request: Request, arquivo: UploadFile = File(...), db: Session = Depends(get_db)):
    """O PCP sobe uma exportação do Plannix (ex.: realizado de ontem) e vê, peça por peça, se o app bate."""
    from . import conferencia as cf
    try:
        df = plannix.ler_exportacao(await arquivo.read())
    except ValueError as e:
        return RedirectResponse(f"/importar?erro={quote(str(e))}", status_code=303)
    r = cf.conferir(db, df)
    return tpl.TemplateResponse(request, "conferencia.html", {"r": r, "arquivo": arquivo.filename, "MOTIVOS": cf.MOTIVOS,
                                                              "sync": _sync_status(db), "base": ultima_base(db)})


@app.post("/importar")
async def importar(arquivo: list[UploadFile] = File(...), db: Session = Depends(get_db)):
    """Aceita um ou vários arquivos de uma vez (ex.: realizado + a realizar do dia). Ordem de processamento:
    pacotes .zip, exportações completas (com data de fabricação), listas a realizar e por último programações."""
    arquivos = [((a.filename or "arquivo"), await a.read()) for a in arquivo if a.filename]
    if not arquivos:
        return RedirectResponse(f"/importar?erro={quote('Escolha pelo menos um arquivo.')}", status_code=303)

    def ordem(x):
        nome, conteudo = x
        n = nome.lower()
        if n.endswith(".zip"):
            return 0
        if n.endswith(".xlsx"):
            return 3
        try:
            df = plannix.ler_exportacao(conteudo)
            com = int(df["Data Fabricação"].map(plannix._data).notna().sum()) if "Data Fabricação" in df.columns else 0
            return 1 if com else 2   # geral e completa antes da lista a realizar
        except ValueError:
            return 2

    msgs = []
    for nome, conteudo in sorted(arquivos, key=ordem):
        try:
            if nome.lower().endswith(".zip"):
                msgs.append(importar_pacote(db, conteudo))
                continue
            (DATA_DIR / "importacoes" / f"{date.today():%Y%m%d}_{secrets.token_hex(3)}_{Path(nome).name}").write_bytes(conteudo)
            if nome.lower().endswith(".xlsx") and autodoc.detectar(conteudo):
                r = autodoc.importar(db, conteudo)
                msgs.append(f"{nome}: Autodoc, {r['arquivos']} desenhos ({r['novos']} novos)"
                            + (f", bloqueados: {', '.join(r['bloqueadas'])}" if r["bloqueadas"] else ", nenhum bloqueado")
                            + (f". Projeto sem obra no Plannix: {', '.join(r['sem_obra'])}" if r["sem_obra"] else "") + ".")
                continue
            from . import ficha as fch
            if fch.detectar(conteudo):
                r = fch.importar(db, conteudo)
                msgs.append(f"{nome}: complementos do Plannix, {r['linhas']} peças ({r['com_itens']} com itens), {r['colunas']} colunas.")
                continue
            if nome.lower().endswith(".xlsx"):
                imp = pg.importar_programacao(db, conteudo, nome)
                msgs.append(f"{nome}: programação importada como nova revisão ({imp.resumo['linhas']} linhas).")
            else:
                imp = plannix.importar_exportacao(db, conteudo, nome)
                r = imp.resumo
                msgs.append(f"{nome}: { {'a_realizar': 'lista a realizar', 'completa': 'realizado', 'geral': 'all data (realizado + a realizar)'}.get(imp.tipo, imp.tipo) }, {r['linhas']} linhas, "
                            f"{r['novas']} peças novas, {r['saiu_lista']} saíram da lista.")
        except (ValueError, zipfile.BadZipFile) as e:
            db.rollback()
            msgs.append(f"{nome}: ERRO, {e}")
            return RedirectResponse(f"/importar?erro={quote(' | '.join(msgs))}", status_code=303)
    return RedirectResponse(f"/importar?msg={quote(' | '.join(msgs))}", status_code=303)


_ocr_fila = ThreadPoolExecutor(max_workers=1)   # OCR é pesado: um por vez, fora da requisição
_ocr_em_andamento: set[int] = set()


def _ocr_em_segundo_plano(pid: int) -> None:
    try:
        with SessionLocal() as db:
            p = db.get(Planta, pid)
            if not p:
                return
            nomes = {n for (n,) in db.execute(select(Peca.peca).where(Peca.obra_id == p.obra_id))}
            e = plantas.extrair(DATA_DIR / p.arquivo, nomes, ocr=True)
            marcas, _ = plantas.alinhar_nomes(e["marcas"], nomes)
            if any(m["t"] in nomes for m in marcas):
                p.marcas = marcas
                (DATA_DIR / "cache" / f"planta_{p.id}.png").unlink(missing_ok=True)
                db.commit()
        (DATA_DIR / "cache" / f"ocr_{pid}.feito").write_text("1")
    except Exception as e:   # não derruba o app; tenta de novo só se a planta for reenviada
        (DATA_DIR / "cache" / f"ocr_{pid}.feito").write_text(f"erro: {e}"[:300])
    finally:
        _ocr_em_andamento.discard(pid)


def lendo_etiquetas(pid: int) -> bool:
    return pid in _ocr_em_andamento


def _garantir_marcas(db: Session, p: Planta) -> None:
    """Confere se as etiquetas da planta batem com as peças da obra. Se nenhuma bate: lê de novo o texto e os
    comentários do PDF; se ainda assim nada, agenda a leitura por OCR (uma vez por planta, em segundo plano)."""
    nomes = {n for (n,) in db.execute(select(Peca.peca).where(Peca.obra_id == p.obra_id))}
    marcas = p.marcas or []
    if not any(m["t"] in nomes for m in marcas):
        try:
            marcas = plantas.extrair(DATA_DIR / p.arquivo)["marcas"]
        except Exception:
            return
    marcas, trocas = plantas.alinhar_nomes(marcas, nomes)
    if marcas != (p.marcas or []) and any(m["t"] in nomes for m in marcas):
        p.marcas = marcas
        (DATA_DIR / "cache" / f"planta_{p.id}.png").unlink(missing_ok=True)
        db.commit()
    if (not any(m["t"] in nomes for m in p.marcas or []) and nomes and p.id not in _ocr_em_andamento
            and not (DATA_DIR / "cache" / f"ocr_{p.id}.feito").exists()):
        _ocr_em_andamento.add(p.id)
        _ocr_fila.submit(_ocr_em_segundo_plano, p.id)


def _salvar_planta(db: Session, o: Obra, titulo: str, dados: bytes) -> Planta:
    rel = f"plantas/{o.sigla}_{secrets.token_hex(4)}.pdf"
    destino = DATA_DIR / rel
    destino.write_bytes(dados)
    try:
        e = plantas.extrair(destino)
    except Exception:
        destino.unlink(missing_ok=True)
        raise ValueError(f"Não consegui ler o PDF '{titulo}'. Confira se é o PDF vetorial do projeto (não escaneado).")
    ordem = (db.scalar(select(func.max(Planta.ordem)).where(Planta.obra_id == o.id)) or 0) + 1
    nomes = {n for (n,) in db.execute(select(Peca.peca).where(Peca.obra_id == o.id))}
    marcas, _ = plantas.alinhar_nomes(e["marcas"], nomes)
    p = Planta(obra_id=o.id, titulo=titulo.strip()[:120], ordem=ordem, arquivo=rel, largura=e["largura"], altura=e["altura"],
               rotacao=e["rotacao"], marcas=marcas)
    db.add(p)
    db.commit()
    _garantir_marcas(db, p)
    return p


def importar_pacote(db: Session, conteudo: bytes) -> str:
    """Pacote .zip: plannix/*.xls (completas primeiro, depois a realizar), programacao/*.xlsx (em ordem de nome)
    e plantas/<sigla da obra>/<título>.pdf. Planta com o mesmo título na obra é substituída."""
    z = zipfile.ZipFile(io.BytesIO(conteudo))
    nomes = sorted(n for n in z.namelist() if not n.endswith("/") and "__MACOSX" not in n)
    xls = [n for n in nomes if n.lower().endswith((".xls", ".txt", ".csv"))]
    progs = [n for n in nomes if n.lower().endswith(".xlsx")]
    pdfs = [n for n in nomes if n.lower().endswith(".pdf")]
    if not (xls or progs or pdfs):
        raise ValueError("O pacote não tem arquivos .xls, .xlsx ou .pdf.")
    completas, listas = [], []
    for n in xls:
        df = plannix.ler_exportacao(z.read(n))
        tem_data = "Data Fabricação" in df.columns and df["Data Fabricação"].map(plannix._data).notna().any()
        (completas if tem_data else listas).append(n)
    feitos = []
    for n in completas + listas:
        plannix.importar_exportacao(db, z.read(n), Path(n).name)
        feitos.append(Path(n).name)
    for n in progs:
        pg.importar_programacao(db, z.read(n), Path(n).name)
        feitos.append(Path(n).name)
    np_ = 0
    for n in pdfs:
        partes = Path(n).parts
        sigla = partes[-2] if len(partes) >= 2 else ""
        o = db.scalar(select(Obra).where(Obra.sigla == sigla))
        if not o:
            raise ValueError(f"Planta '{n}': a pasta deve ter a sigla da obra no Plannix (ex.: plantas/8246/...). Obra '{sigla}' não encontrada.")
        titulo = re.sub(r"^\d+\s*[-_.]\s*", "", Path(n).stem)
        for velha in [p for p in o.plantas if p.titulo == titulo]:
            (DATA_DIR / velha.arquivo).unlink(missing_ok=True)
            (DATA_DIR / "cache" / f"planta_{velha.id}.png").unlink(missing_ok=True)
            db.delete(velha)
        db.commit()
        _salvar_planta(db, o, titulo, z.read(n))
        np_ += 1
    return f"Pacote importado: {len(completas)} exportações completas, {len(listas)} listas a realizar, {len(progs)} programações e {np_} plantas."


def _atrib_obra(db: Session, obra: Obra) -> dict[int, list[dict]]:
    """Etiquetas de todas as folhas da obra, cada uma com um código único do Plannix (sem repetir entre folhas)."""
    fs = sorted(obra.plantas, key=lambda p: (chave_natural(p.titulo or ""), p.id))
    for p in fs:
        _garantir_marcas(db, p)
    return atribuir_obra([(p.id, plantas.dentro(p.marcas, p.area)) for p in fs], unidades_da_obra(db, obra.id),
                         {p.id: set(p.tipos_fora or []) for p in fs})


def _linhas_qualidade(db: Session, o: Obra, rej: dict) -> list[dict]:
    """Linhas da Qualidade de uma obra, com as plantas onde cada código aparece."""
    from . import qualidade as ql
    ao = _atrib_obra(db, o) if o.plantas else {}
    pcod: dict[str, list] = defaultdict(list)
    for p in sorted(o.plantas, key=lambda p: (chave_natural(p.titulo or ""), p.id)):
        for c in sorted({m["cod"] for m in ao.get(p.id, []) if m.get("cod")} & set(rej)):
            pcod[c].append([p.id, p.titulo])
    rq = ql.linhas(db, o.id, pcod)
    for r in rq:
        r["obra_id"], r["obra"] = o.id, o.nome
    return rq


# ---------------------------------------------------------------- acessórios (estoque, baixas, necessidade)
def fch_chave_nat(t: str):
    from . import ficha as fch
    return fch.chave_nat(t)


def _quem(request: Request) -> str:
    u = getattr(request.state, "usuario", None)
    return (u.nome if u else "") or "app"


def _num(v: str) -> float | None:
    v = (v or "").strip().replace(" ", "")
    if not v:
        return None
    if "," in v:
        v = v.replace(".", "").replace(",", ".")
    try:
        return float(v)
    except ValueError:
        return None


@app.get("/acessorios", response_class=HTMLResponse)
def acessorios_painel(request: Request, db: Session = Depends(get_db)):
    from . import acessorios as ac
    r = ac.painel(db, pl.hoje_bahia())
    return tpl.TemplateResponse(request, "acessorios.html", {"r": r, "fmt": ac.fmt, "aba": "painel", "base": ultima_base(db),
                                                             "flash": request.session.pop("flash", None), "pode": request.state.nivel_pagina >= 2,
                                                             "familias": sorted({l["a"].familia for l in r["linhas"]})})


@app.get("/acessorios/item/{aid}", response_class=HTMLResponse)
def acessorio_ver(request: Request, aid: int, db: Session = Depends(get_db)):
    from . import acessorios as ac
    a = db.get(Acessorio, aid) or _404()
    movs = list(db.scalars(select(MovAcessorio).where(MovAcessorio.acessorio_id == aid).order_by(MovAcessorio.quando.desc(), MovAcessorio.id.desc()).limit(300)))
    obras = ac.por_obra(db)["itens"].get(a.chave, {}).get("obras", {})
    s = ac.saldos(db).get(aid)
    return tpl.TemplateResponse(request, "acessorio_item.html", {"a": a, "movs": movs, "obras": obras, "s": s, "fmt": ac.fmt, "TIPOS": ac.TIPOS,
                                                                 "aba": "", "base": ultima_base(db), "flash": request.session.pop("flash", None),
                                                                 "pode": request.state.nivel_pagina >= 2})


@app.post("/acessorios/item/{aid}")
def acessorio_salvar(request: Request, aid: int, minimo: str = Form(""), obs: str = Form(""), db: Session = Depends(get_db)):
    a = db.get(Acessorio, aid) or _404()
    a.minimo = _num(minimo)
    a.obs = obs.strip()[:300]
    db.commit()
    _flash(request, "Acessório atualizado.")
    return RedirectResponse(f"/acessorios/item/{aid}", status_code=303)


@app.get("/acessorios/baixa", response_class=HTMLResponse)
def acessorios_baixa(request: Request, dia: str = "", q: str = "", db: Session = Depends(get_db)):
    from . import acessorios as ac
    d = _data(dia) or pl.hoje_bahia()
    achadas = []
    if q.strip():
        t = f"%{q.strip()}%"
        achadas = list(db.scalars(select(Peca).join(Obra).where(Obra.ativa.is_(True), (Peca.peca.ilike(t)) | (Peca.codigo.ilike(t)))
                                  .order_by(Peca.fabricada, Peca.peca).limit(40)))
    hoje0 = datetime.combine(pl.hoje_bahia(), datetime.min.time())
    movs = list(db.scalars(select(MovAcessorio).where(MovAcessorio.tipo == "baixa", MovAcessorio.quando >= hoje0 - timedelta(days=6))
                           .order_by(MovAcessorio.quando.desc(), MovAcessorio.id)))
    lotes: dict = {}
    for m in movs:
        lotes.setdefault(m.lote or str(m.id), []).append(m)
    cat = {a.id: a for a in db.scalars(select(Acessorio))}
    return tpl.TemplateResponse(request, "acessorios_baixa.html", {
        "dia": d, "pecas": ac.pecas_do_dia(db, d), "q": q, "achadas": achadas, "lotes": list(lotes.items())[:60], "cat": cat,
        "hoje0": hoje0, "fmt": ac.fmt, "aba": "baixa", "base": ultima_base(db), "flash": request.session.pop("flash", None),
        "pode": request.state.nivel_pagina >= 2, "itens": sorted((a for a in cat.values() if a.familia not in ac.FORA), key=lambda a: (a.familia, a.nome))})


@app.get("/acessorios/baixa/{codigo}", response_class=HTMLResponse)
def acessorios_baixa_peca(request: Request, codigo: str, db: Session = Depends(get_db)):
    from . import acessorios as ac
    p = db.scalar(select(Peca).where(Peca.codigo == codigo)) or _404()
    its = ac.itens_da_peca(db, p, cad.de_peca(cad.indice(db, [p.obra_id]), p))
    cat = ac.garantir(db, {i["chave"]: i for i in its})
    for i in its:
        i["id"] = cat[i["chave"]].id
    ja = list(db.scalars(select(MovAcessorio).where(MovAcessorio.tipo == "baixa", MovAcessorio.codigo == codigo)))
    from . import programacao as pg
    rev = pg.revisao_atual(db)
    ip = db.scalar(select(ItemProg).where(ItemProg.revisao_id == rev.id, ItemProg.codigo == codigo).order_by(ItemProg.data.desc())) if rev else None
    return tpl.TemplateResponse(request, "acessorios_baixa_peca.html", {
        "p": p, "its": its, "ja": ja, "cat": {a.id: a for a in cat.values()}, "ip": ip, "fmt": ac.fmt, "aba": "baixa",
        "base": ultima_base(db), "pode": request.state.nivel_pagina >= 2})


@app.post("/acessorios/baixa/{codigo}")
async def acessorios_baixa_peca_gravar(request: Request, codigo: str, db: Session = Depends(get_db)):
    from . import acessorios as ac
    p = db.scalar(select(Peca).where(Peca.codigo == codigo)) or _404()
    f = await request.form()
    un = _num(str(f.get("unidades", "1"))) or 1
    linhas = []
    for k, v in f.multi_items():
        if k.startswith("q_"):
            q = _num(str(v))
            proj = _num(str(f.get("p_" + k[2:], "")))
            linhas.append({"acessorio_id": int(k[2:]), "qtd": q, "projeto": proj * un if proj is not None else None})
    n = ac.baixar(db, _quem(request), linhas, obra=p.obra.nome if p.obra else "", peca=p.peca, codigo=p.codigo,
                  nave=str(f.get("nave", ""))[:10], obs=str(f.get("obs", "")))
    _flash(request, f"Baixa de {p.peca} registrada: {n} acessório(s)." if n else "Nada baixado: nenhuma quantidade preenchida.")
    return RedirectResponse("/acessorios/baixa", status_code=303)


@app.post("/acessorios/avulsa")
def acessorios_avulsa(request: Request, acessorio_id: int = Form(...), qtd: str = Form(...), obra: str = Form(""), obs: str = Form(""),
                      db: Session = Depends(get_db)):
    from . import acessorios as ac
    db.get(Acessorio, acessorio_id) or _404()
    q = _num(qtd)
    n = ac.baixar(db, _quem(request), [{"acessorio_id": acessorio_id, "qtd": q}], obra=obra, obs=obs) if q else 0
    _flash(request, "Baixa avulsa registrada." if n else "Informe a quantidade.")
    return RedirectResponse("/acessorios/baixa", status_code=303)


@app.post("/acessorios/lote/{lote}/desfazer")
def acessorios_desfazer(request: Request, lote: str, db: Session = Depends(get_db)):
    """Desfaz uma baixa do dia (engano na hora de registrar)."""
    hoje0 = datetime.combine(pl.hoje_bahia(), datetime.min.time())
    ms = list(db.scalars(select(MovAcessorio).where(MovAcessorio.lote == lote[:40], MovAcessorio.tipo == "baixa", MovAcessorio.quando >= hoje0)))
    for m in ms:
        db.delete(m)
    db.commit()
    _flash(request, "Baixa desfeita." if ms else "Só dá para desfazer baixa feita hoje.")
    return RedirectResponse("/acessorios/baixa", status_code=303)


@app.get("/acessorios/estoque", response_class=HTMLResponse)
def acessorios_estoque(request: Request, db: Session = Depends(get_db)):
    from . import acessorios as ac
    r = ac.painel(db, pl.hoje_bahia())
    usados = {l["a"].id for l in r["linhas"]}
    cat = sorted((a for a in db.scalars(select(Acessorio)) if a.familia not in ac.FORA), key=lambda a: (a.id not in usados, a.familia, fch_chave_nat(a.nome)))
    sal = ac.saldos(db)
    ult = list(db.scalars(select(MovAcessorio).where(MovAcessorio.tipo.in_(["entrada", "contagem", "ajuste"]))
                          .order_by(MovAcessorio.quando.desc(), MovAcessorio.id.desc()).limit(40)))
    return tpl.TemplateResponse(request, "acessorios_estoque.html", {
        "cat": cat, "sal": sal, "usados": usados, "ult": ult, "fmt": ac.fmt, "TIPOS": ac.TIPOS, "aba": "estoque", "base": ultima_base(db),
        "flash": request.session.pop("flash", None), "pode": request.state.nivel_pagina >= 2,
        "cmap": {a.id: a for a in cat}, "familias": [f for f, _ in __import__("app.ficha", fromlist=["FAMILIAS"]).FAMILIAS] + ["Outros"]})


@app.post("/acessorios/entrada")
def acessorios_entrada(request: Request, acessorio_id: int = Form(...), qtd: str = Form(...), obs: str = Form(""), db: Session = Depends(get_db)):
    db.get(Acessorio, acessorio_id) or _404()
    q = _num(qtd)
    if not q or q <= 0:
        _flash(request, "Erro: informe a quantidade recebida.")
    else:
        db.add(MovAcessorio(acessorio_id=acessorio_id, tipo="entrada", qtd=q, quem=_quem(request), obs=obs.strip()[:300]))
        db.commit()
        _flash(request, "Entrada registrada.")
    return RedirectResponse("/acessorios/estoque", status_code=303)


@app.post("/acessorios/contagem")
async def acessorios_contagem(request: Request, db: Session = Depends(get_db)):
    """Contagem (inventário): só os itens preenchidos; o valor contado passa a ser o saldo. A diferença fica registrada."""
    from . import acessorios as ac
    f = await request.form()
    sal = ac.saldos(db)
    n, difs = 0, 0
    agora = datetime.now()
    for k, v in f.multi_items():
        if not k.startswith("c_"):
            continue
        q = _num(str(v))
        if q is None or q < 0:
            continue
        aid = int(k[2:])
        s = sal.get(aid)
        esperado = s["saldo"] if s and s["contagem"] else None
        obs = f"esperado {ac.fmt(esperado)}" if esperado is not None else "primeira contagem"
        if esperado is not None and abs(q - esperado) > 1e-9:
            difs += 1
        db.add(MovAcessorio(acessorio_id=aid, tipo="contagem", qtd=q, quem=_quem(request), quando=agora, obs=obs))
        n += 1
    db.commit()
    _flash(request, f"Contagem salva: {n} item(ns){f', {difs} com diferença do esperado' if difs else ''}." if n else "Nenhum item contado.")
    volta = str(f.get("volta", ""))
    return RedirectResponse(volta if volta.startswith("/acessorios") else "/acessorios/estoque", status_code=303)


@app.post("/acessorios/novo")
def acessorios_novo(request: Request, nome: str = Form(...), familia: str = Form("Outros"), un: str = Form("un"), dim: str = Form(""),
                    mat: str = Form(""), db: Session = Depends(get_db)):
    from . import acessorios as ac
    nome = nome.strip()
    if not nome:
        _flash(request, "Erro: informe o nome do acessório.")
        return RedirectResponse("/acessorios/estoque", status_code=303)
    k = ac.chave_item(familia or "Outros", nome, un.strip() or "un", dim, mat)
    if db.scalar(select(Acessorio).where(Acessorio.chave == k)):
        _flash(request, "Esse acessório já existe.")
    else:
        db.add(Acessorio(chave=k, nome=nome[:160], familia=(familia or "Outros")[:60], un=(un.strip() or "un")[:20],
                         dim=dim.strip()[:80], mat=mat.strip()[:80]))
        db.commit()
        _flash(request, "Acessório cadastrado.")
    return RedirectResponse("/acessorios/estoque", status_code=303)


def _acessorios_obra(db: Session, obra: str) -> dict:
    from . import acessorios as ac
    po = ac.por_obra(db)
    nc = ac.necessidades(db, pl.hoje_bahia())
    nomes = sorted(po["obras"], key=lambda n: (-(po["obras"][n]["pecas"] - po["obras"][n]["feitas"]), n))
    sel = obra if obra in po["obras"] else (nomes[0] if nomes else "")
    cat = {a.chave: a for a in db.scalars(select(Acessorio))}
    sal = ac.saldos(db)
    bx: dict = defaultdict(float)
    for m in db.scalars(select(MovAcessorio).where(MovAcessorio.tipo == "baixa", MovAcessorio.obra == sel)):
        bx[m.acessorio_id] += m.qtd
    linhas = []
    for k, m in po["itens"].items():
        o = m["obras"].get(sel)
        if not o:
            continue
        a = cat.get(k)
        s_ = sal.get(a.id) if a else None
        saldo = s_["saldo"] if s_ and s_["contagem"] else None
        e = nc["esta"].get(k, {}).get("obras", {}).get(sel, 0.0)
        pr = nc["prox"].get(k, {}).get("obras", {}).get(sel, 0.0)
        e_tot = nc["esta"].get(k, {}).get("total", 0.0)
        if saldo is None:
            sit = ("sem contagem", "neutro")
        elif e_tot and saldo < e_tot:
            sit = ("estoque não cobre a semana", "falta")
        elif (e or pr) and saldo < e_tot + nc["prox"].get(k, {}).get("total", 0.0):
            sit = ("falta na próxima", "atencao")
        else:
            sit = ("ok", "ok")
        pecas = sorted(({"nome": n, **v} for n, v in o["pecas"].items()), key=lambda x: (x["n"] == x["feitas"], fch_chave_nat(x["nome"])))
        linhas.append({"k": k, "a": a, "familia": m["familia"], "nome": m["nome"], "un": m["un"], "dim": m["dim"], "mat": m["mat"],
                       "projeto": o["projeto"], "feito": o["feito"], "falta": o["projeto"] - o["feito"], "esta": e, "prox": pr,
                       "baixado": bx.get(a.id, 0.0) if a else 0.0, "saldo": saldo, "sit": sit, "pecas": pecas})
    linhas.sort(key=lambda l: (l["familia"], fch_chave_nat(l["nome"]), l["dim"]))
    cards = []
    for n in nomes:
        r = po["obras"][n]
        cards.append({"nome": n, "pecas": r["pecas"], "feitas": r["feitas"], "itens": len(r["itens"]),
                      "prog": sum(1 for k in r["itens"] if nc["esta"].get(k, {}).get("obras", {}).get(n) or nc["prox"].get(k, {}).get("obras", {}).get(n))})
    return {"cards": cards, "sel": sel, "linhas": linhas, "nc": nc, "resumo": po["obras"].get(sel)}


def _acessorios_consolidado(db: Session) -> dict:
    """Todas as obras ativas: por obra e por item, projeto (peças do projeto), aplicado (nas peças fabricadas) e falta
    aplicar; no total por item, o saldo atual da fábrica (última contagem + entradas − baixas)."""
    from . import acessorios as ac
    po = ac.por_obra(db)
    cat = ac.garantir(db, po["itens"])
    sal = ac.saldos(db)
    ordem = lambda k: (po["itens"][k]["familia"], fch_chave_nat(po["itens"][k]["nome"]), po["itens"][k]["dim"])
    itens, obras = [], {}
    for k in sorted(po["itens"], key=ordem):
        m, a = po["itens"][k], cat.get(k)
        s_ = sal.get(a.id) if a else None
        proj = sum(o["projeto"] for o in m["obras"].values())
        feito = sum(o["feito"] for o in m["obras"].values())
        saldo = s_["saldo"] if s_ and s_["contagem"] else None
        base = {"k": k, "id": a.id if a else None, **{c: m[c] for c in ("familia", "nome", "un", "dim", "mat")}, "car": m.get("carac") or {}}
        itens.append({**base, "projeto": proj, "feito": feito, "falta": proj - feito, "saldo": saldo,
                      "contagem": s_["contagem"] if s_ else None, "n_obras": len(m["obras"]), "obras": "|" + "|".join(m["obras"]) + "|"})
        for ob, o in m["obras"].items():
            obras.setdefault(ob, []).append({**base, "projeto": o["projeto"], "feito": o["feito"], "falta": o["projeto"] - o["feito"]})
    obras = [{"pecas": po["obras"].get(n, {}).get("pecas", 0), "feitas": po["obras"].get(n, {}).get("feitas", 0), "nome": n, "itens": obras[n],
              "projeto": sum(x["projeto"] for x in obras[n]), "feito": sum(x["feito"] for x in obras[n]), "falta": sum(x["falta"] for x in obras[n])}
             for n in sorted(obras)]
    return {"itens": itens, "obras": obras}


@app.get("/acessorios/consolidado", response_class=HTMLResponse)
def acessorios_consolidado(request: Request, db: Session = Depends(get_db)):
    from . import acessorios as ac
    r = _acessorios_consolidado(db)
    return tpl.TemplateResponse(request, "acessorios_consolidado.html", {**r, "fmt": ac.fmt, "aba": "consolidado", "base": ultima_base(db),
                                                                         "flash": request.session.pop("flash", None), "pode": request.state.nivel_pagina >= 2,
                                                                         "familias": sorted({x["familia"] for x in r["itens"]})})


@app.get("/acessorios/consolidado/excel")
def acessorios_consolidado_excel(db: Session = Depends(get_db)):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    r = _acessorios_consolidado(db)
    wb = Workbook()
    f, fb = Font(name="Arial"), Font(name="Arial", bold=True)
    azul, cinza = PatternFill("solid", fgColor="1F3A5F"), PatternFill("solid", fgColor="E8EDF3")
    num = "#,##0.##;-#,##0.##;-"

    def cab(ws, linha, cols, larg):
        for i, t in enumerate(cols, 1):
            c = ws.cell(row=linha, column=i, value=t)
            c.font, c.fill = Font(name="Arial", bold=True, color="FFFFFF"), azul
            c.alignment = Alignment(wrap_text=True, vertical="center")
        from openpyxl.utils import get_column_letter
        for i, w in enumerate(larg, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = f"A{linha + 1}"      # texto: não cria a célula (senão o append pula uma linha)

    # 1) por obra: blocos com subtotal
    ws = wb.active
    ws.title = "Por obra"
    ws["A1"], ws["A2"] = "Acessórios por obra · aplicado e falta aplicar", f"Obras ativas. Aplicado = nas peças fabricadas. Gerado em {datetime.now(plannix.BAHIA):%d/%m/%Y %H:%M}."
    ws["A1"].font, ws["A2"].font = Font(name="Arial", bold=True, size=13), f
    CAR = [("Nº detalhe", "det", 11), ("Dim A (mm)", "a", 9), ("Dim B (mm)", "b", 9), ("Dim C (mm)", "c", 9), ("Peso un (kg)", "peso_un", 10),
           ("Volume un", "vol_un", 9), ("Aço un (kg)", "aco_un", 9), ("Código auxiliar", "cod_aux", 13), ("Código terceiro", "cod_terc", 13),
           ("Aplicado na", "etapa", 14), ("Revisão", "rev", 8)]
    car = lambda x: [x["car"].get(k) for _, k, _ in CAR]
    cab(ws, 4, ["Obra", "Família", "Acessório", "Medidas", "Material", "Un.", "Projeto", "Aplicado", "Falta aplicar"] + [c[0] for c in CAR],
        (30, 20, 22, 18, 14, 6, 11, 11, 12) + tuple(c[2] for c in CAR))
    lin, subt = 5, []
    for o in r["obras"]:
        ini = lin
        for x in o["itens"]:
            ws.append([o["nome"], x["familia"], x["nome"], x["dim"], x["mat"], x["un"], x["projeto"], x["feito"], f"=G{lin}-H{lin}"] + car(x))
            lin += 1
        ws.append([f"Total {o['nome']}", None, None, None, None, None, f"=SUM(G{ini}:G{lin - 1})", f"=SUM(H{ini}:H{lin - 1})", f"=SUM(I{ini}:I{lin - 1})"])
        subt.append(lin)
        lin += 1
    for row in ws.iter_rows(min_row=5, max_row=lin - 1):
        for c in row:
            c.font = fb if c.row in subt else f
            if c.row in subt:
                c.fill = cinza
            if 7 <= c.column <= 9:
                c.number_format = num
    # 2) total por item com saldo
    w2 = wb.create_sheet("Total por item")
    cab(w2, 1, ["Família", "Acessório", "Medidas", "Material", "Un.", "Obras", "Projeto", "Aplicado", "Falta aplicar", "Saldo atual", "Saldo − falta"]
        + [c[0] for c in CAR], (20, 22, 18, 14, 6, 7, 11, 11, 12, 11, 12) + tuple(c[2] for c in CAR))
    for i, x in enumerate(r["itens"], 2):
        w2.append([x["familia"], x["nome"], x["dim"], x["mat"], x["un"], x["n_obras"], x["projeto"], x["feito"], f"=G{i}-H{i}", x["saldo"],
                   f'=IF(J{i}="","",J{i}-I{i})'] + car(x))
        for c in w2[i]:
            c.font = f
            if 7 <= c.column <= 11:
                c.number_format = num
    n = len(r["itens"]) + 1
    w2.cell(row=n + 2, column=1, value="Saldo atual: última contagem + entradas − baixas lançadas no app; vazio = sem contagem.").font = Font(name="Arial", italic=True)
    b = io.BytesIO()
    wb.save(b)
    return Response(b.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="acessorios_por_obra_{date.today():%Y-%m-%d}.xlsx"'})


@app.get("/acessorios/neoprene", response_class=HTMLResponse)
def acessorios_neoprene(request: Request, db: Session = Depends(get_db)):
    """Placas de neoprene de 1 m² a pedir: peças a expedir + planejamento oficial, encaixadas por espessura."""
    from . import acessorios as ac
    return tpl.TemplateResponse(request, "acessorios_neoprene.html", {"r": ac.neoprene(db, date.today()), "fmt": ac.fmt, "aba": "neoprene"})


@app.get("/acessorios/obras", response_class=HTMLResponse)
def acessorios_obras(request: Request, obra: str = "", db: Session = Depends(get_db)):
    from . import acessorios as ac
    r = _acessorios_obra(db, obra)
    fams = []
    for l in r["linhas"]:
        if not fams or fams[-1][0] != l["familia"]:
            fams.append((l["familia"], []))
        fams[-1][1].append(l)
    return tpl.TemplateResponse(request, "acessorios_obras.html", {**r, "fams": fams, "fmt": ac.fmt, "aba": "obras", "base": ultima_base(db)})


@app.get("/acessorios/obras/excel")
def acessorios_obras_excel(obra: str = "", db: Session = Depends(get_db)):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    r = _acessorios_obra(db, obra)
    r["sel"] or _404()
    wb = Workbook()
    ws = wb.active
    ws.title = "Acessórios"
    cab = ["Família", "Acessório", "Medidas", "Material", "Un.", "Projeto", "Nas fabricadas", "Falta aplicar", "Esta semana", "Próxima semana", "Baixado", "Estoque (geral)"]
    ws.append([f"Acessórios · {r['sel']}"])
    ws.append([f"Esta semana {r['nc']['semana'][0]:%d/%m} a {r['nc']['semana'][1]:%d/%m}; próxima {r['nc']['proxsem'][0]:%d/%m} a {r['nc']['proxsem'][1]:%d/%m}. Estoque é o geral da fábrica (todas as obras)."])
    ws.append([])
    ws.append(cab)
    for l in r["linhas"]:
        ws.append([l["familia"], l["nome"], l["dim"], l["mat"], l["un"], l["projeto"], l["feito"], l["falta"], l["esta"] or None, l["prox"] or None,
                   l["baixado"] or None, l["saldo"]])
    w2 = wb.create_sheet("Por peça")
    w2.append(["Família", "Acessório", "Medidas", "Material", "Un.", "Peça", "Produto", "Por unidade", "Unidades", "Fabricadas", "Falta aplicar"])
    for l in r["linhas"]:
        for p in l["pecas"]:
            w2.append([l["familia"], l["nome"], l["dim"], l["mat"], l["un"], p["nome"], p["produto"], p["por_un"], p["n"], p["feitas"], p["q"] - p["qf"]])
    azul = PatternFill("solid", fgColor="1F3A5F")
    for w, linha in ((ws, 4), (w2, 1)):
        for c in w[linha]:
            c.font = Font(name="Arial", bold=True, color="FFFFFF")
            c.fill = azul
            c.alignment = Alignment(wrap_text=True, vertical="center")
        for row in w.iter_rows(min_row=linha + 1):
            for c in row:
                c.font = Font(name="Arial")
                if isinstance(c.value, float):
                    c.number_format = "#,##0.##"
        w.freeze_panes = w.cell(row=linha + 1, column=3)
        for col, larg in zip("ABCDEFGHIJKL", (22, 24, 18, 14, 6, 11, 12, 12, 11, 11, 10, 12)):
            w.column_dimensions[col].width = larg
    ws["A1"].font = Font(name="Arial", bold=True, size=13)
    b = io.BytesIO()
    wb.save(b)
    nome = re.sub(r"[^A-Za-z0-9_-]+", "_", r["sel"])[:40]
    return Response(b.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="Acessorios_{nome}.xlsx"'})


@app.get("/qualidade/peca/{codigo}")
def qualidade_peca(codigo: str, db: Session = Depends(get_db)):
    from . import qualidade as ql
    return {"eventos": ql.detalhe(db, codigo[:30])}


@app.get("/qualidade", response_class=HTMLResponse)
def qualidade_ver(request: Request, db: Session = Depends(get_db)):
    """Módulo Qualidade: peças rejeitadas de todas as obras, com as etapas em steps e filtros."""
    from . import qualidade as ql
    ids = [i for (i,) in db.execute(select(Rejeicao.obra_id).where(Rejeicao.obra_id.is_not(None)).distinct())]
    obras = sorted((db.get(Obra, i) for i in ids), key=lambda o: (o.prioridade or 99, o.nome))
    rq, ob, pls = [], [], []
    for o in obras:
        linhas = _linhas_qualidade(db, o, ql.por_peca(db, o.id))
        rq += linhas
        ob.append({"id": o.id, "nome": o.nome, "n": len(linhas)})
        cont: dict[int, int] = defaultdict(int)
        for r in linhas:
            for pid, _ in r["plantas"]:
                cont[pid] += 1
        for p in sorted(o.plantas, key=lambda p: (chave_natural(p.titulo or ""), p.id)):
            if cont[p.id]:
                pls.append({"id": p.id, "obra": o.id, "nome": (f"{o.nome} · " if len(obras) > 1 else "") + p.titulo, "n": cont[p.id]})
    ordem = {"aberta": 0, "substituida": 1, "liberada": 2}
    rq.sort(key=lambda r: (ordem[r["sit"]], -(r["ultima"].toordinal() if r["ultima"] else 0), r["peca"]))
    dados = [[r["codigo"], r["peca"], r["obra_id"], r["obra"], [pid for pid, _ in r["plantas"]], r["plantas"][0][1] if r["plantas"] else "",
              "".join({"rj": "r", "lb": "l", "ok": "o", "nf": "n"}[x] for x in r["st"]), r["sit"], r["novo"],
              r["ultima"].strftime("%d/%m/%Y") if r["ultima"] else ""] for r in rq]
    return tpl.TemplateResponse(request, "qualidade.html", {"rq": rq, "dados": dados, "obras": ob, "plantas": pls, "PASSOS": ql.PASSOS,
                                                            "qual_b": json.loads(_cfg(db, "qualidade_banco") or "null"), "base": ultima_base(db)})


@app.get("/obras/{obra_id}", response_class=HTMLResponse)
def obra(request: Request, obra_id: int, db: Session = Depends(get_db)):
    o = db.get(Obra, obra_id) or _404()
    st = status_da_obra(db, o.id)
    ao = _atrib_obra(db, o)
    dz = desenhadas(ao)
    from . import qualidade as ql
    rej = ql.por_peca(db, o.id)
    mont = {c for (c,) in db.execute(select(Peca.codigo).where(Peca.obra_id == o.id, (Peca.montada.is_(True)) | (Peca.data_montada.is_not(None))))}
    pl = []
    for p in o.plantas:
        cods = {m["cod"] for m in ao[p.id] if m.get("cod")}
        pl.append(dict(p=p, r=resumo(status_folha(ao[p.id], st, dz)), mont=len(cods & mont), rej=len(cods & set(rej)),
                       rej_ab=sum(1 for c in cods if c in rej and rej[c]["aberta"])))
    rq = ql.linhas(db, o.id)
    bruto = unidades_da_obra(db, o.id, escopo=False)
    fora = {n: len(us) - (st[n].total if n in st else 0) for n, us in bruto.items()}
    fora = {n: k for n, k in fora.items() if k > 0}
    from . import montagem as mt
    return tpl.TemplateResponse(request, "obra.html", {"o": o, "r": resumo(st), "prod": por_produto(st), "plantas": pl,
                                                       "base": ultima_base(db), "fora": fora, "fun": mt.funil(db, o.id),
                                                       "rq": rq, "PASSOS": ql.PASSOS,
                                                       "rq_passo": [sum(1 for r in rq if r["st"][i] in ("rj", "lb")) for i in range(len(ql.PASSOS))], "qual_ok": bool(_cfg(db, "qualidade_banco"))})


@app.post("/obras/{obra_id}")
def obra_editar(obra_id: int, nome: str = Form(...), prioridade: str = Form(""), ativa: str = Form(""), db: Session = Depends(get_db)):
    o = db.get(Obra, obra_id) or _404()
    novo = nome.strip()[:80] or o.nome
    plannix.renomear_obra(db, o.nome, novo)
    o.nome = novo
    o.ativa = bool(ativa)
    o.prioridade = int(prioridade) if prioridade.strip().isdigit() else None
    db.commit()
    return RedirectResponse(f"/obras/{obra_id}", status_code=303)


@app.post("/obras/{obra_id}/plantas")
async def planta_upload(obra_id: int, titulo: str = Form(...), arquivo: UploadFile = File(...), db: Session = Depends(get_db)):
    o = db.get(Obra, obra_id) or _404()
    if not (arquivo.filename or "").lower().endswith(".pdf"):
        raise HTTPException(400, "Envie a planta em PDF.")
    try:
        _salvar_planta(db, o, titulo, await arquivo.read())
    except ValueError as e:
        raise HTTPException(400, str(e))
    return RedirectResponse(f"/obras/{obra_id}", status_code=303)


@app.post("/plantas/{pid}/excluir")
def planta_excluir(pid: int, db: Session = Depends(get_db)):
    p = db.get(Planta, pid) or _404()
    (DATA_DIR / "cache" / f"ocr_{pid}.feito").unlink(missing_ok=True)
    oid = p.obra_id
    (DATA_DIR / p.arquivo).unlink(missing_ok=True)
    (DATA_DIR / "cache" / f"planta_{pid}.png").unlink(missing_ok=True)
    db.delete(p)
    db.commit()
    return RedirectResponse(f"/obras/{oid}", status_code=303)


@app.get("/plantas/{pid}", response_class=HTMLResponse)
def planta_ver(request: Request, pid: int, db: Session = Depends(get_db)):
    p = db.get(Planta, pid) or _404()
    _garantir_marcas(db, p)
    st = status_da_obra(db, p.obra_id)
    caminho = DATA_DIR / p.arquivo
    png, zoom = plantas.imagem_base(caminho, p.id)
    ao = _atrib_obra(db, p.obra)
    atrib = ao[p.id]
    stf = status_folha(atrib, st, desenhadas(ao))
    marcas = plantas.marcas_tela(caminho, atrib, st, zoom)
    nomes = sorted(stf, key=lambda k: (stf[k].produto, chave_natural(k)))
    with pymupdf.open(caminho) as doc:
        pg0 = doc[0]
        mtx = pg0.rotation_matrix * pymupdf.Matrix(zoom, zoom)
        fora = [r * mtx for r in plantas.sombras(pg0.mediabox.width, pg0.mediabox.height, p.area)]
    fora = [dict(x=round(r.x0), y=round(r.y0), w=round(r.width), h=round(r.height)) for r in fora]
    return tpl.TemplateResponse(request, "planta.html", {
        "p": p, "o": p.obra, "marcas": marcas, "w": round(p.largura * zoom), "h": round(p.altura * zoom), "linhas": [stf[k] for k in nomes],
        "r": resumo(stf), "base": ultima_base(db), "fora": fora, "flash": request.session.pop("flash", None),
        "sem": sum(s.sem for s in stf.values()), "nao_desenhadas": sum(s.nao_desenhadas for s in stf.values()), "LEGENDA": LEGENDA_UNID,
        "tipos": tipos_da_folha(atrib, unidades_da_obra(db, p.obra_id), set(p.tipos_fora or [])),
        "irmas": list(db.scalars(select(Obra).where(Obra.sigla == p.obra.sigla, Obra.id != p.obra_id).order_by(Obra.nome)))})


@app.get("/plantas/{pid}/montagem", response_class=HTMLResponse)
def planta_montagem(request: Request, pid: int, db: Session = Depends(get_db)):
    """Montagem na planta: estágio de cada peça (do pátio à montagem), quem apoia em quem, frente e gargalos."""
    from . import montagem as mt
    p = db.get(Planta, pid) or _404()
    _garantir_marcas(db, p)
    caminho = DATA_DIR / p.arquivo
    png, zoom = plantas.imagem_base(caminho, p.id)
    t = mt.tela(db, p, caminho, zoom, _atrib_obra(db, p.obra)[p.id])
    return tpl.TemplateResponse(request, "planta_montagem.html", {
        "p": p, "o": p.obra, "t": t, "w": round(p.largura * zoom), "h": round(p.altura * zoom), "ESTAGIOS": mt.ESTAGIOS,
        "COR": mt.COR, "ROTULO": mt.ROTULO, "fun": mt.funil(db, p.obra_id), "base": ultima_base(db),
        "pode": request.state.nivel_pagina >= 2, "flash": request.session.pop("flash", None)})


@app.post("/plantas/{pid}/ligacao")
async def planta_ligacao(request: Request, pid: int, db: Session = Depends(get_db)):
    """Corrige uma ligação de montagem: 'de' passa a depender (ou deixa de depender) de 'para'."""
    from . import montagem as mt
    p = db.get(Planta, pid) or _404()
    j = await request.json()
    de, para = str(j.get("de", ""))[:120], str(j.get("para", ""))[:120]
    caminho = DATA_DIR / p.arquivo
    png, zoom = plantas.imagem_base(caminho, p.id)
    t = mt.tela(db, p, caminho, zoom, _atrib_obra(db, p.obra)[p.id])
    idx = {m["k"]: i for i, m in enumerate(t["marcas"])}
    if de not in idx or para not in idx or de == para:
        return JSONResponse({"ok": False, "erro": "Peça não encontrada nesta planta."}, status_code=400)
    existe = idx[para] in t["dep"].get(idx[de], [])
    p.ligacoes, feito = mt.alternar_ligacao(p.ligacoes, de, para, existe, idx[para] in t["dep0"].get(idx[de], []))
    db.commit()
    return {"ok": True, "feito": feito}


@app.post("/plantas/{pid}/ligacoes/limpar")
def planta_ligacoes_limpar(request: Request, pid: int, db: Session = Depends(get_db)):
    p = db.get(Planta, pid) or _404()
    p.ligacoes = None
    db.commit()
    _flash(request, "Ligações voltaram para as deduzidas pela planta.")
    return RedirectResponse(f"/plantas/{pid}/montagem", status_code=303)


@app.post("/api/montagem")
async def montagem_automatica(request: Request, db: Session = Depends(get_db)):
    """Expedição e montagem de cada peça, lidas do banco do Plannix pelo notebook (montagem.sql)."""
    import gzip
    from . import montagem as mt
    if not _token_pc_ok(request, db):
        return JSONResponse({"ok": False, "erro": "Token inválido. Gere um novo em Importar dados."}, status_code=401)
    conteudo = await request.body()
    if request.headers.get("content-encoding", "") == "gzip":
        conteudo = gzip.decompress(conteudo)
    try:
        r = mt.importar(db, conteudo)
    except Exception as e:
        db.rollback()
        return JSONResponse({"ok": False, "erro": str(e)[:300]}, status_code=400 if isinstance(e, ValueError) else 500)
    _cfg_grava(db, "montagem_banco", json.dumps({"quando": datetime.now(plannix.BAHIA).strftime("%d/%m/%Y %H:%M"), **r}, ensure_ascii=False))
    _cfg_grava(db, "montagem_erro", "")
    db.commit()
    return {"ok": True, **r}


@app.post("/api/qualidade")
async def qualidade_automatica(request: Request, db: Session = Depends(get_db)):
    """Rejeições da qualidade de cada peça, lidas do banco do Plannix pelo notebook (qualidade.sql)."""
    import gzip
    from . import qualidade as ql
    if not _token_pc_ok(request, db):
        return JSONResponse({"ok": False, "erro": "Token inválido. Gere um novo em Importar dados."}, status_code=401)
    conteudo = await request.body()
    if request.headers.get("content-encoding", "") == "gzip":
        conteudo = gzip.decompress(conteudo)
    try:
        r = ql.importar(db, conteudo)
    except Exception as e:
        db.rollback()
        return JSONResponse({"ok": False, "erro": str(e)[:300]}, status_code=400 if isinstance(e, ValueError) else 500)
    _cfg_grava(db, "qualidade_banco", json.dumps({"quando": datetime.now(plannix.BAHIA).strftime("%d/%m/%Y %H:%M"), **r}, ensure_ascii=False))
    _cfg_grava(db, "qualidade_erro", "")
    db.commit()
    return {"ok": True, "eventos": r["eventos"], "pecas": r["pecas"]}


@app.post("/api/qualidade/erro")
async def qualidade_erro(request: Request, db: Session = Depends(get_db)):
    return await _erro_consulta(request, db, "qualidade_erro")


@app.post("/api/etapas")
async def etapas_automatica(request: Request, db: Session = Depends(get_db)):
    """Bips das etapas da fábrica (RDF), lidos do banco do Plannix pelo notebook (etapas.sql)."""
    import gzip
    from . import rdf
    if not _token_pc_ok(request, db):
        return JSONResponse({"ok": False, "erro": "Token inválido. Gere um novo em Importar dados."}, status_code=401)
    conteudo = await request.body()
    if request.headers.get("content-encoding", "") == "gzip":
        conteudo = gzip.decompress(conteudo)
    try:
        r = rdf.importar_etapas(db, conteudo)
    except Exception as e:
        db.rollback()
        return JSONResponse({"ok": False, "erro": str(e)[:300]}, status_code=400 if isinstance(e, ValueError) else 500)
    _cfg_grava(db, "etapas_banco", json.dumps({"quando": datetime.now(plannix.BAHIA).strftime("%d/%m/%Y %H:%M"), **r}, ensure_ascii=False))
    _cfg_grava(db, "etapas_erro", "")
    db.commit()
    return {"ok": True, "bips": r["bips"], "pecas": r["pecas"], "equipes": r["equipes"]}


@app.post("/api/subformas")
async def subformas_automatica(request: Request, db: Session = Depends(get_db)):
    """Catálogo de subformas e programação do Plannix por peça (subformas.sql), para a planilha de upload."""
    import gzip
    from . import subformas as sf
    if not _token_pc_ok(request, db):
        return JSONResponse({"ok": False, "erro": "Token inválido. Gere um novo em Importar dados."}, status_code=401)
    conteudo = await request.body()
    if request.headers.get("content-encoding", "") == "gzip":
        conteudo = gzip.decompress(conteudo)
    try:
        r = sf.importar(db, conteudo)
    except Exception as e:
        db.rollback()
        return JSONResponse({"ok": False, "erro": str(e)[:300]}, status_code=400 if isinstance(e, ValueError) else 500)
    _cfg_grava(db, "subformas_banco", json.dumps({"quando": datetime.now(plannix.BAHIA).strftime("%d/%m/%Y %H:%M"), **r}, ensure_ascii=False))
    _cfg_grava(db, "subformas_erro", "")
    db.commit()
    return {"ok": True, **r}


@app.post("/api/subformas/erro")
async def subformas_erro(request: Request, db: Session = Depends(get_db)):
    return await _erro_consulta(request, db, "subformas_erro")


@app.post("/api/estoque")
async def estoque_automatica(request: Request, db: Session = Depends(get_db)):
    """Estoque de aço do Plannix (entradas, movimentos, saldos e consumo), lido pelo notebook (estoque.sql)."""
    import gzip
    from . import estoque_aco
    if not _token_pc_ok(request, db):
        return JSONResponse({"ok": False, "erro": "Token inválido. Gere um novo em Importar dados."}, status_code=401)
    conteudo = await request.body()
    if request.headers.get("content-encoding", "") == "gzip":
        conteudo = gzip.decompress(conteudo)
    try:
        r = estoque_aco.importar(db, conteudo)
    except Exception as e:
        db.rollback()
        return JSONResponse({"ok": False, "erro": str(e)[:300]}, status_code=400 if isinstance(e, ValueError) else 500)
    _cfg_grava(db, "estoque_banco", json.dumps({"quando": datetime.now(plannix.BAHIA).strftime("%d/%m/%Y %H:%M"), **r}, ensure_ascii=False))
    _cfg_grava(db, "estoque_erro", "")
    db.commit()
    return {"ok": True, **r}


@app.post("/api/estoque/erro")
async def estoque_erro(request: Request, db: Session = Depends(get_db)):
    return await _erro_consulta(request, db, "estoque_erro")


@app.get("/estoque", response_class=HTMLResponse)
def estoque_ver(request: Request, db: Session = Depends(get_db)):
    """Estoque de aço (CA-50, CA-60...) pelo Plannix: entradas cadastradas menos saídas."""
    from . import estoque_aco
    return tpl.TemplateResponse(request, "estoque.html", {"r": estoque_aco.resumo(db), "info": estoque_aco.info(db),
                                                           "erro": json.loads(_cfg(db, "estoque_erro") or "null"),
                                                           "pode": request.state.nivel_pagina >= 2, "flash": request.session.pop("flash", None)})


@app.post("/estoque/contagem")
async def estoque_contagem(request: Request, db: Session = Depends(get_db)):
    """Contagem física do inventário por material (kg): vira o estoque de partida da tela de estoque."""
    from . import estoque_aco
    f = await request.form()
    data = str(f.get("data", "")).strip()
    try:
        datetime.strptime(data, "%Y-%m-%d")
    except ValueError:
        _flash(request, "Erro: informe a data da contagem.")
        return RedirectResponse("/estoque", status_code=303)
    itens = {}
    for k, v in f.multi_items():
        if k.startswith("kg_") and str(v).strip():
            nome = str(f.get("nome_" + k[3:], "")).strip()
            q = _num(str(v))
            if nome and q is not None and q >= 0:
                itens[nome] = round(q * (1000 if f.get("un") == "t" else 1), 3)
    estoque_aco.gravar_contagem(db, data, itens, _quem(request))
    db.commit()
    _flash(request, f"Contagem de {datetime.strptime(data, '%Y-%m-%d'):%d/%m/%Y} salva: {len(itens)} materiais.")
    return RedirectResponse("/estoque", status_code=303)


@app.post("/api/etapas/erro")
async def etapas_erro(request: Request, db: Session = Depends(get_db)):
    return await _erro_consulta(request, db, "etapas_erro")


@app.post("/api/montagem/erro")
async def montagem_erro(request: Request, db: Session = Depends(get_db)):
    return await _erro_consulta(request, db, "montagem_erro")


async def _erro_consulta(request: Request, db: Session, chave: str):
    """O notebook não conseguiu rodar uma consulta: guarda o erro e as colunas das tabelas para corrigir a consulta."""
    import gzip
    if not _token_pc_ok(request, db):
        return JSONResponse({"ok": False, "erro": "Token inválido."}, status_code=401)
    conteudo = await request.body()
    if request.headers.get("content-encoding", "") == "gzip":
        conteudo = gzip.decompress(conteudo)
    try:
        j = json.loads(conteudo.decode("utf-8"))
    except Exception:
        j = {"erro": conteudo.decode("latin-1")[:500]}
    _cfg_grava(db, chave, json.dumps({"quando": datetime.now(plannix.BAHIA).strftime("%d/%m/%Y %H:%M"),
                                                "erro": str(j.get("erro", ""))[:1000], "colunas": str(j.get("colunas", ""))[:60000]},
                                               ensure_ascii=False))
    db.commit()
    return {"ok": True}


@app.post("/plantas/{pid}/obra")
def planta_mover(request: Request, pid: int, obra_id: int = Form(...), db: Session = Depends(get_db)):
    """Planta de uma etapa do Plannix: passa para a obra (etapa) certa da mesma sigla."""
    p = db.get(Planta, pid) or _404()
    o = db.get(Obra, obra_id) or _404()
    if o.sigla != p.obra.sigla:
        _flash(request, "Erro: só dá para mover entre etapas da mesma obra do Plannix.")
    else:
        p.obra_id, p.tipos_fora = o.id, None
        db.commit()
        _flash(request, f"Planta passou para {o.nome}.")
    return RedirectResponse(f"/plantas/{pid}", status_code=303)


@app.post("/plantas/{pid}/tipos")
async def planta_tipos(request: Request, pid: int, db: Session = Depends(get_db)):
    """Quais tipos do Plannix (item|produto|seção) são da estrutura desenhada nesta folha. Os desmarcados não entram."""
    p = db.get(Planta, pid) or _404()
    form = await request.form()
    todos = set(form.getlist("todos"))
    dentro = set(form.getlist("dentro"))
    antes = set(p.tipos_fora or [])
    p.tipos_fora = sorted((antes - todos) | (todos - dentro))   # lista (mesmo vazia) = folha conferida
    db.commit()
    n = len(todos - dentro)
    _flash(request, f"Peças desta folha ajustadas: {n} tipo(s) de outra estrutura não entram mais." if n else "Peças desta folha: todos os tipos entram.")
    return RedirectResponse(f"/plantas/{pid}", status_code=303)


@app.post("/plantas/{pid}/area")
def planta_area(request: Request, pid: int, de: str = Form(""), ate: str = Form(""), todas: str = Form(""), remover: str = Form(""),
                db: Session = Depends(get_db)):
    """Área de atuação: só os eixos 'de' a 'ate' são nossos (o resto da planta é de outra empresa)."""
    p = db.get(Planta, pid) or _404()
    alvo = list(p.obra.plantas) if todas else [p]
    if remover:
        for x in alvo:
            x.area = None
        db.commit()
        _flash(request, "Área de atuação removida: a planta inteira volta a contar.")
        return RedirectResponse(f"/plantas/{pid}", status_code=303)
    if not (de.strip().isdigit() and ate.strip().isdigit()):
        _flash(request, "Erro: informe os eixos inicial e final (números).")
        return RedirectResponse(f"/plantas/{pid}", status_code=303)
    d, a = int(de), int(ate)
    ok, ruins = [], []
    for x in alvo:
        if x.eixos is None:
            x.eixos = plantas.eixos(DATA_DIR / x.arquivo)
        f = plantas.faixa(x.eixos or [], d, a)
        if f:
            x.area = {"de": d, "ate": a, "x0": f[0], "x1": f[1]}
            ok.append(x.titulo)
        else:
            ruins.append(x.titulo)
    db.commit()
    _flash(request, (f"Área de atuação: eixos {d} a {a} em {len(ok)} planta(s)." if ok else "")
           + (f" Erro: não achei os eixos {d} e {a} em: {', '.join(ruins)}." if ruins else ""))
    return RedirectResponse(f"/plantas/{pid}", status_code=303)


@app.get("/plantas/{pid}/imagem")
def planta_imagem(pid: int, db: Session = Depends(get_db)):
    p = db.get(Planta, pid) or _404()
    png, _ = plantas.imagem_base(DATA_DIR / p.arquivo, p.id)
    return FileResponse(png, media_type="image/png", headers={"Cache-Control": "max-age=86400"})


@app.get("/plantas/{pid}/a2.pdf")
def planta_a2(pid: int, db: Session = Depends(get_db)):
    p = db.get(Planta, pid) or _404()
    _garantir_marcas(db, p)
    st = status_da_obra(db, p.obra_id)
    ao = _atrib_obra(db, p.obra)
    atrib = ao[p.id]
    aviso = ""
    if p.tipos_fora is None and tipos_da_folha(atrib, unidades_da_obra(db, p.obra_id)):
        aviso = "PRELIMINAR: há peças de mesmo nome em outras estruturas da obra ainda não conferidas nesta folha."
    pdf = plantas.pdf_a2(DATA_DIR / p.arquivo, atrib, status_folha(atrib, st, desenhadas(ao)), f"{p.obra.nome.upper()} - {p.titulo.upper()}",
                         ultima_base(db), p.area, aviso)
    nome = f"Avanco_{p.obra.nome}_{p.titulo}_{date.today():%d-%m}.pdf".replace(" ", "_")
    ascii_ = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode()
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f"inline; filename=\"{ascii_}\"; filename*=UTF-8''{quote(nome)}"})


def _404():
    raise HTTPException(404, "Não encontrado.")


# ======================================================== programação e programado x realizado
tpl.env.globals.update(CAUSAS=pg.CAUSAS, COR_STATUS=pg.COR_STATUS, DIAS=pg.DIAS, STATUS=pg.STATUS, timedelta=timedelta)


def _rev(db: Session, rev: int | None) -> RevisaoProg | None:
    return db.get(RevisaoProg, rev) if rev else pg.revisao_atual(db)


def _revisoes(db: Session):
    return db.scalars(select(RevisaoProg).where(RevisaoProg.nome != "VIRTUAL · Próxima semana")
                      .order_by(RevisaoProg.criada_em.desc(), RevisaoProg.id.desc())).all()


def _data(s: str | None) -> date | None:
    try:
        return date.fromisoformat(s) if s else None
    except ValueError:
        return None


@app.get("/programacao", response_class=HTMLResponse)
def programacao_dia(request: Request, rev: int | None = None, dia: str | None = None, obra: str = "", nave: str = "",
                    produto: str = "", peca: str = "", situacao: str = "", db: Session = Depends(get_db)):
    r = _rev(db, rev)
    if not r:
        return tpl.TemplateResponse(request, "programacao.html", {"r": None, "revs": [], "base": ultima_base(db)})
    dias = sorted(set(db.scalars(select(ItemProg.data).where(ItemProg.revisao_id == r.id))))
    d = _data(dia) or date.today()
    if d not in dias:
        futuros = [x for x in dias if x >= d]
        d = futuros[0] if futuros else dias[-1]
    f = {"obra": obra.strip(), "nave": nave.strip(), "produto": produto.strip(), "peca": peca.strip()}
    busca = f["peca"].upper()

    def passa(l) -> bool:
        i = l.item
        return ((not f["obra"] or i.obra == f["obra"]) and (not f["nave"] or i.nave == f["nave"])
                and (not f["produto"] or i.produto == f["produto"])
                and (not busca or busca in (i.peca or "").upper() or busca in (i.codigo or "")))

    oc = _ocultas(db)
    todas = [l for l in pg.linhas(db, r, d, d) if l.item.obra not in oc]
    opcoes = {"obra": sorted({l.item.obra for l in todas if l.item.obra}), "nave": sorted({l.item.nave for l in todas if l.item.nave}),
              "produto": sorted({l.item.produto for l in todas if l.item.produto})}
    ls = [l for l in todas if passa(l)]
    tot = pg.totais(ls)   # indicadores não dependem do filtro de situação
    feitos = ("NO PRAZO", "COM ATRASO", "DATA A CONFIRMAR")
    sit = {"sim": lambda s: s in feitos, "nao": lambda s: s == "NÃO REALIZADA", "pendente": lambda s: s == "PENDENTE",
           "atraso": lambda s: s == "COM ATRASO", "confirmar": lambda s: s == "DATA A CONFIRMAR"}.get(situacao)
    f["situacao"] = situacao if sit else ""
    if sit:
        ls = [l for l in ls if sit(l.status)]
    acum = pg.totais([l for l in pg.linhas(db, r, r.inicio, d) if passa(l) and l.item.obra not in oc])
    seg = d - timedelta(days=d.weekday())
    semana = [seg + timedelta(days=k) for k in range(6)]
    i = dias.index(d)
    # fabricadas no dia (Plannix) que não estavam programadas para o dia: adiantadas ou fora da programação
    usados = {l.item.codigo for l in todas if l.item.codigo} | {l.troca for l in todas if l.troca}
    prog_rev = {it.codigo: it for it in r.itens if it.codigo}
    fora = []
    for p in db.scalars(select(Peca).where(Peca.data_fabricacao == d).order_by(Peca.peca)):
        if p.codigo in usados or p.obra.nome in oc:
            continue
        it = prog_rev.get(p.codigo)
        fora.append({"p": p, "obra": p.obra.nome, "prog": it.data if it else None, "forma": it.forma if it else ""})
    fora.sort(key=lambda x: (x["prog"] is None, x["obra"], chave_natural(x["p"].peca)))
    return tpl.TemplateResponse(request, "programacao.html", {
        "r": r, "revs": _revisoes(db), "dias": dias, "d": d, "ant": dias[i - 1] if i else None, "prox": dias[i + 1] if i + 1 < len(dias) else None,
        "ls": ls, "tot": tot, "acum": acum, "semana": semana, "f": f, "opcoes": opcoes, "hoje": date.today(), "base": ultima_base(db),
        "fora": fora, "fora_vol": sum(x["p"].volume or 0 for x in fora)})


def _ocup_ctx(db: Session, rev: int | None, de: str | None, ate: str | None):
    r = db.get(RevisaoProg, rev) if rev else db.scalar(select(RevisaoProg).order_by(RevisaoProg.criada_em.desc(), RevisaoProg.id.desc()))
    if not r:
        return None, None
    datas = list(db.scalars(select(ItemProg.data).where(ItemProg.revisao_id == r.id)))
    ult = max(datas) if datas else r.fim
    fim_plano = date.fromisoformat(r.relatorio["fim"]) if (r.relatorio or {}).get("fim") else (r.fim or ult)
    ini = _data(de) or max(min(date.today(), ult), r.inicio)
    fim = _data(ate) or min(ult, fim_plano)   # rascunho: o período planejado (sem os dias do remanejamento)
    return r, ocup.calcular(db, r, ini, max(fim, ini))


@app.get("/programacao/ocupacao", response_class=HTMLResponse)
def ocupacao_tela(request: Request, rev: int | None = None, de: str | None = None, ate: str | None = None,
                  db: Session = Depends(get_db)):
    r, c = _ocup_ctx(db, rev, de, ate)
    if not r:
        return RedirectResponse("/programacao", status_code=303)
    return tpl.TemplateResponse(request, "ocupacao.html", {"r": r, "revs": _revisoes(db), "c": c, "cor": ocup.cor, "NAVES": ocup.NAVES,
                                                          "base": ultima_base(db), "agora": datetime.now()})


@app.get("/programacao/ocupacao.xlsx")
def ocupacao_planilha(rev: int | None = None, de: str | None = None, ate: str | None = None, db: Session = Depends(get_db)):
    r, c = _ocup_ctx(db, rev, de, ate)
    if not r:
        raise HTTPException(404)
    d0, d1 = (c["dias"][0], c["dias"][-1]) if c["dias"] else (date.today(), date.today())
    return Response(ocup.planilha(c, r), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="Ocupacao_formas_{d0:%d-%m}_a_{d1:%d-%m}.xlsx"'})


@app.get("/programacao/quadro", response_class=HTMLResponse)
def programacao_quadro(request: Request, rev: int | None = None, db: Session = Depends(get_db)):
    r = _rev(db, rev)
    if not r:
        return RedirectResponse("/programacao", status_code=303)
    ls = pg.linhas(db, r)
    dias = sorted({l.item.data for l in ls})
    formas = sorted({(l.item.nave or "-", l.item.forma or "-") for l in ls})
    cel = {}
    for l in ls:
        c = cel.setdefault((l.item.forma or "-", l.item.data), {"n": 0, "ok": 0, "pend": 0})
        c["n"] += l.qtd
        c["ok"] += l.qtd if l.status in ("NO PRAZO", "COM ATRASO", "DATA A CONFIRMAR") else 0
        c["pend"] += l.qtd if l.status == "PENDENTE" else 0
    return tpl.TemplateResponse(request, "quadro.html", {"r": r, "revs": _revisoes(db), "dias": dias, "formas": formas, "cel": cel,
                                                         "hoje": date.today(), "base": ultima_base(db)})


def _pxr_ctx(request: Request, db: Session) -> dict | None:
    """Recorte do programado x realizado a partir da URL (revisão, semana/datas, obra, nave, tipo de peça, status)."""
    qp = request.query_params
    per = pxr.periodo(db, qp, _rev(db, None))
    r = per["rev"]
    if not r:
        return None
    ini, fim = per["ini"], per["fim"]
    oc = _ocultas(db)
    todas = [l for l in pg.linhas(db, r, ini, fim) if l.item.obra not in oc]
    f = {k: qp.get(k, "") for k in ("obra", "nave", "produto", "status")}
    ls = pxr.filtrar(todas, f)
    # semana anterior, mesmo recorte, na revisão que cobre aquela data
    ant_ini, ant_fim = ini - timedelta(days=7), fim - timedelta(days=7)
    r_ant = pxr.revisao_para(db, ant_ini)
    ls_ant = pxr.filtrar([l for l in pg.linhas(db, r_ant, ant_ini, ant_fim) if l.item.obra not in oc], f) if r_ant else []
    a = pxr.analisar(ls, ls_ant)
    lista = [l for l in pxr.so_status(ls, f["status"] or "atrasadas") if l.status not in ("PENDENTE", "SEM INFORMAÇÃO")]
    lista.sort(key=lambda l: (l.item.data, l.item.nave, l.item.forma, l.item.obra, l.item.peca))
    ad_idx = autodoc.indice(db)
    obra_id = {o.nome: o.id for o in db.scalars(select(Obra))}
    for l in ls:
        l.ad = autodoc.resumo(autodoc.de(ad_idx, obra_id.get(l.item.obra), l.item.peca)) if l.item.obra in obra_id else None
    nomes = {"obra": "Obra", "nave": "Nave", "produto": "Tipo de peça"}
    filtros_txt = ", ".join(f"{nomes[k]}: {v}" for k, v in f.items() if v and k in nomes)
    if f["status"] and f["status"] != "atrasadas":
        filtros_txt = ", ".join(x for x in (filtros_txt, "Lista: " + pxr.FILTROS_STATUS[f["status"]][0]) if x)
    return {"r": r, "revs": _revisoes(db), "ini": ini, "fim": fim, "semanas": per["semanas"], "semana": per["semana"],
            "f": f, "op": pxr.opcoes(todas), "a": a, "tot": a["tot"] or pxr.vazio(), "lista": lista,
            "ant_ini": ant_ini, "ant_fim": ant_fim, "filtros_txt": filtros_txt, "todas": ls,
            "FILTROS_STATUS": pxr.FILTROS_STATUS, "base": ultima_base(db),
            "qs": "&".join(f"{k}={quote(v)}" for k, v in qp.items() if v)}


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard_tela(request: Request, db: Session = Depends(get_db)):
    """Cards do período, matriz obra|etapa > tipo > peça x mês/dia e avanço por tipo de peça."""
    from . import dashboard
    return tpl.TemplateResponse(request, "dashboard.html", {**dashboard.montar(db, request.query_params), "base": ultima_base(db)})


@app.get("/pxr", response_class=HTMLResponse)
def pxr_tela(request: Request, db: Session = Depends(get_db)):
    ctx = _pxr_ctx(request, db)
    if not ctx:
        return tpl.TemplateResponse(request, "pxr.html", {"r": None, "revs": [], "base": ultima_base(db)})
    return tpl.TemplateResponse(request, "pxr.html", ctx)


@app.get("/pxr/relatorio", response_class=HTMLResponse)
def pxr_relatorio(request: Request, db: Session = Depends(get_db)):
    ctx = _pxr_ctx(request, db)
    if not ctx:
        return RedirectResponse("/pxr", status_code=303)
    ctx["emitido"] = datetime.now(plannix.BAHIA).strftime("%d/%m/%Y %H:%M")
    u = request.state.usuario
    ctx["autor"] = (u.nome if u and getattr(u, "nome", "") else "")
    return tpl.TemplateResponse(request, "pxr_relatorio.html", ctx)


@app.get("/pxr/pendencias", response_class=HTMLResponse)
def pxr_pendencias(request: Request, db: Session = Depends(get_db)):
    """O que ficou para trás: peças não realizadas do recorte, para imprimir."""
    ctx = _pxr_ctx(request, db)
    if not ctx:
        return RedirectResponse("/pxr", status_code=303)
    ordem = "obra" if request.query_params.get("por") == "obra" else "tipo"
    ctx["p"] = pxr.pendencias(ctx["todas"], ordem)
    ctx["emitido"] = datetime.now(plannix.BAHIA).strftime("%d/%m/%Y %H:%M")
    ctx["qs_sem_por"] = "&".join(f"{k}={quote(v)}" for k, v in request.query_params.items() if v and k != "por")
    return tpl.TemplateResponse(request, "pxr_pendencias.html", ctx)


@app.get("/pxr/tabela")
def pxr_tabela(request: Request, db: Session = Depends(get_db)):
    """Programado x realizado no layout da planilha de programação, para a produção."""
    ctx = _pxr_ctx(request, db)
    if not ctx:
        return RedirectResponse("/pxr", status_code=303)
    nome = f"Programado_x_Realizado_{ctx['ini']:%d-%m}_a_{ctx['fim']:%d-%m}.xlsx"
    return Response(pxr.tabela_programacao(ctx), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})


@app.get("/pxr/planilha")
def pxr_planilha(request: Request, db: Session = Depends(get_db)):
    ctx = _pxr_ctx(request, db)
    if not ctx:
        return RedirectResponse("/pxr", status_code=303)
    nome = f"programado_x_realizado_{ctx['ini']:%d-%m}_a_{ctx['fim']:%d-%m-%Y}.xlsx"
    return Response(pxr.planilha(ctx), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})


@app.post("/apontamentos/{item_id}")
def apontar(item_id: int, dados: dict = Body(...), db: Session = Depends(get_db)):
    it = db.get(ItemProg, item_id) or _404()
    ap = it.apontamento or Apontamento(item_id=it.id)
    if "realizado" in dados:
        v = (dados["realizado"] or "").upper()
        ap.realizado = v if v in ("S", "N") else None
    if "data_execucao" in dados:
        try:
            ap.data_execucao = date.fromisoformat(dados["data_execucao"]) if dados["data_execucao"] else None
        except (TypeError, ValueError):
            raise HTTPException(400, "Data de execução inválida.")
    for k, lim in (("comentario", 500), ("ocorrido", 300), ("causa", 60), ("acao", 300), ("responsavel", 80)):
        if k in dados:
            setattr(ap, k, str(dados[k] or "")[:lim])
    ap.atualizado_em = datetime.now()
    db.add(ap)
    db.commit()
    db.refresh(it)
    peca = db.scalar(select(Peca).where(Peca.codigo == it.codigo)) if it.codigo else None
    acomp = bool(db.scalar(select(Peca.id).join(Obra).where(Obra.nome == it.obra).limit(1)))
    st, _ = pg.classificar(it, peca, ap, date.today(), acomp)
    return {"ok": True, "status": st, "cor": pg.COR_STATUS[st], "realizado": ap.realizado or ""}


@app.post("/programacao/revisoes/{rid}/excluir")
def revisao_excluir(rid: int, db: Session = Depends(get_db)):
    r = db.get(RevisaoProg, rid) or _404()
    db.delete(r)
    db.commit()
    return RedirectResponse("/programacao", status_code=303)


# ---------------------------------------------------------------- fôrmas e layout das naves
def _num(v: str) -> float | None:
    v = (v or "").strip().replace(",", ".")
    return float(v) if v else None


@app.get("/formas", response_class=HTMLResponse)
def formas_tela(request: Request, dia: str | None = None, sel: int | None = None, db: Session = Depends(get_db)):
    d = _data(dia) or date.today()
    vig = fm.vigentes(db, d)
    naves = []
    for n, nome in fm.NAVES.items():
        fs = [f for f in vig if f.nave == n]
        w, h = fm.dimensoes_nave(fs)
        naves.append({"cod": n, "nome": nome, "formas": fs, "w": w, "h": h, "cap": fm.capacidade_dia(fs, d)})
    todas = list(db.scalars(select(Forma).order_by(Forma.nave, Forma.codigo, Forma.inicio)))
    return tpl.TemplateResponse(request, "formas.html", {
        "d": d, "naves": naves, "todas": todas, "sel": db.get(Forma, sel) if sel else None, "fm": fm,
        "tamanho": fm.tamanho, "altura": fm.altura, "base": ultima_base(db)})


@app.post("/formas/{fid}/posicao")
def forma_posicao(fid: int, dados: dict = Body(...), db: Session = Depends(get_db)):
    f = db.get(Forma, fid) or _404()
    # a posição vale para todas as versões da mesma fôrma (é o mesmo lugar no chão)
    for v in db.scalars(select(Forma).where(Forma.codigo == f.codigo)):
        v.x, v.y = max(0.0, round(float(dados["x"]) * 2) / 2), max(0.0, round(float(dados["y"]) * 2) / 2)
    db.commit()
    return {"ok": True}


def _preencher(f: Forma, campos: dict) -> None:
    f.nave = campos["nave"] if campos["nave"] in fm.NAVES else f.nave
    f.nome = campos["nome"].strip()[:60] or f.nome
    f.tipo = campos["tipo"] if campos["tipo"] in fm.TIPOS else "linear"
    f.secao = campos["secao"].strip()[:40]
    f.secoes_aceitas = campos["secoes_aceitas"].strip()[:120]
    f.produtos = campos["produtos"].strip().upper()[:120]
    f.comprimento = _num(campos["comprimento"])
    f.capacidade = _num(campos["capacidade"]) or 1
    f.ritmo_dias = max(1, int(_num(campos["ritmo_dias"]) or 1))
    f.inicio, f.fim = _data(campos["inicio"]), _data(campos["fim"])
    f.situacao = campos["situacao"] if campos["situacao"] in fm.SITUACOES else "ativa"
    f.obs = campos["obs"].strip()[:300]


async def _campos(request: Request) -> dict:
    fd = await request.form()
    ks = ["codigo", "nave", "nome", "tipo", "secao", "secoes_aceitas", "produtos", "comprimento", "capacidade", "ritmo_dias", "inicio", "fim",
          "situacao", "obs", "dia", "versao_em"]
    return {k: str(fd.get(k, "") or "") for k in ks}


@app.post("/formas/nova")
async def forma_nova(request: Request, db: Session = Depends(get_db)):
    c = await _campos(request)
    codigo = re.sub(r"[^A-Z0-9-]", "", (c["codigo"] or "").upper())[:30] or f"{c['nave']}X{secrets.token_hex(2).upper()}"
    if db.scalar(select(Forma.id).where(Forma.codigo == codigo)):
        raise HTTPException(400, f"Já existe fôrma com o código {codigo}. Use 'nova versão' para mudar uma fôrma existente.")
    f = Forma(codigo=codigo, nave="N1", nome=codigo, x=2, y=2)
    _preencher(f, c)
    vizinhas = [v for v in db.scalars(select(Forma).where(Forma.nave == f.nave))]
    f.y = max([v.y for v in vizinhas] + [-1]) + 3   # entra numa linha nova da nave; depois é só arrastar
    db.add(f)
    db.commit()
    return RedirectResponse(f"/formas?dia={c['dia']}&sel={f.id}", status_code=303)


@app.post("/formas/{fid}")
async def forma_editar(request: Request, fid: int, db: Session = Depends(get_db)):
    f = db.get(Forma, fid) or _404()
    c = await _campos(request)
    em = _data(c["versao_em"])
    if em:
        # nova versão a partir de uma data: a atual vale até a véspera, a nova herda posição e código
        if f.inicio and em <= f.inicio:
            raise HTTPException(400, "A nova versão tem que começar depois do início da versão atual.")
        nova = Forma(codigo=f.codigo, x=f.x, y=f.y)
        _preencher(nova, c)
        nova.inicio, nova.fim = em, f.fim
        f.fim = em - timedelta(days=1)
        db.add(nova)
        db.commit()
        return RedirectResponse(f"/formas?dia={em}&sel={nova.id}", status_code=303)
    antes = Forma(nave=f.nave, nome=f.nome, comprimento=f.comprimento)
    _preencher(f, c)
    if (antes.nave, antes.nome, antes.comprimento) != (f.nave, f.nome, f.comprimento):
        # a programação guarda a fôrma pelo nome: as peças programadas nela (todas as revisões) acompanham a fôrma
        for i in db.scalars(select(ItemProg).where(ItemProg.forma.is_not(None), ItemProg.forma != "")):
            if fm.item_e_da_forma(i.forma, antes):
                i.forma, i.nave = f.nome_completo, f.nave
    db.commit()
    return RedirectResponse(f"/formas?dia={c['dia']}&sel={f.id}", status_code=303)


@app.post("/formas/{fid}/excluir")
def forma_excluir(fid: int, dia: str = Form(""), db: Session = Depends(get_db)):
    f = db.get(Forma, fid) or _404()
    db.delete(f)
    db.commit()
    return RedirectResponse(f"/formas?dia={dia}", status_code=303)


@app.get("/formas/{fid}/detalhe", response_class=HTMLResponse)
def forma_detalhe(request: Request, fid: int, dia: str | None = None, db: Session = Depends(get_db)):
    """Conteúdo do pop-up: dados da fôrma, o que está programado nela e peças a fazer que cabem nela."""
    f = db.get(Forma, fid) or _404()
    d = _data(dia) or date.today()
    r = pg.revisao_atual(db)
    prog = [l for l in pg.linhas(db, r, d) if l.item.forma and fm.item_e_da_forma(l.item.forma, f)] if r else []
    por_dia, ocup = {}, {}
    for l in prog:
        i = l.item
        ocup[i.data] = ocup.get(i.data, 0) + ((i.comprimento or 0) * l.qtd if f.tipo != "unidade" else l.qtd)
        g = por_dia.setdefault(i.data, {})
        k = (i.obra, i.peca, i.secao, i.comprimento, l.status)   # peças iguais numa linha só
        if k not in g:
            g[k] = {"obra": i.obra, "peca": i.peca, "secao": i.secao, "comp": i.comprimento, "status": l.status, "qtd": 0}
        g[k]["qtd"] += l.qtd
    por_dia = {k: list(v.values()) for k, v in por_dia.items()}
    # peças a fazer que cabem: seção da fôrma (ou adaptação) e comprimento até o útil
    programados = {l.item.codigo for l in prog if l.item.codigo}
    q = select(Peca).join(Obra).where(Peca.fabricada.is_(False), Obra.ativa.is_(True))
    cabem = [p for p in db.scalars(q) if fm.aceita(f, p.produto, p.secao, p.comprimento)]
    cabem.sort(key=lambda p: (p.obra.prioridade or 99, p.obra.nome, p.produto, chave_natural(p.peca)))
    resumo_cabem = Counter(p.obra.nome for p in cabem)
    return tpl.TemplateResponse(request, "_forma_detalhe.html", {
        "f": f, "d": d, "r": r, "por_dia": dict(sorted(por_dia.items())), "ocup": ocup, "cabem": cabem[:80], "n_cabem": len(cabem),
        "resumo_cabem": resumo_cabem.most_common(), "programados": programados, "fm": fm})


# ---------------------------------------------------------------- quadro de planejamento (arrastar peças para as fôrmas)
@app.get("/planejar", response_class=HTMLResponse)
def planejar_tela(request: Request, rev: int | None = None, dia: str | None = None, de: str | None = None, ate: str | None = None,
                  visao: str = "", db: Session = Depends(get_db)):
    if visao != "dia":
        return planejar_quadro(request, rev, de or dia, ate, db)
    r = _rev(db, rev)
    hoje = date.today()
    d = _data(dia) or hoje
    # dias oferecidos: período da revisão e as próximas 3 semanas, sem domingos
    base = {hoje + timedelta(days=k) for k in range(-3, 22)}
    if r and r.inicio and r.fim:
        base |= {r.inicio + timedelta(days=k) for k in range((r.fim - r.inicio).days + 1)}
    base.add(d)
    dias = sorted(x for x in base if x.weekday() != 6)
    vig = [f for f in db.scalars(select(Forma).order_by(Forma.nave, Forma.y, Forma.x)) if f.vigente(d)]
    por, sobra = pl.itens_por_forma(db, r, d, vig) if r else ({}, [])
    naves = []
    for n, nome in fm.NAVES.items():
        fs = [f for f in vig if f.nave == n]
        w, h = fm.dimensoes_nave(fs)
        linhas = []
        for f in fs:
            cap, us = pl.capacidade(f, d), pl.uso(f, por.get(f.id, []))
            linhas.append({"f": f, "cap": cap, "uso": us, "n": sum(i.qtd for i in por.get(f.id, [])),
                           "secoes": sorted(fm.secoes(f)), "produtos": [fm._norm(x) for x in (f.produtos or "").split(",") if x.strip()]})
        tot_cap = sum(x["cap"] for x in linhas if x["f"].tipo != "unidade")
        tot_uso = sum(x["uso"] for x in linhas if x["f"].tipo != "unidade")
        naves.append({"cod": n, "nome": nome, "linhas": linhas, "w": w, "h": h, "cap": tot_cap, "uso": tot_uso})
    falt = pl.faltantes(db, r) if r else []
    i = dias.index(d)
    rp_ini = hoje + timedelta(days=1)
    while rp_ini.weekday() == 6:
        rp_ini += timedelta(days=1)
    rp_fim = max(r.fim, rp_ini) if r and r.fim else rp_ini + timedelta(days=13)
    return tpl.TemplateResponse(request, "planejar.html", {
        "r": r, "revs": _revisoes(db), "d": d, "dias": dias, "ant": dias[i - 1] if i else None, "prox": dias[i + 1] if i + 1 < len(dias) else None,
        "naves": naves, "sobra": sobra, "falt": falt, "obras": sorted({g["obra"] for g in falt}), "produtos": sorted({g["produto"] for g in falt}),
        "tamanho": fm.tamanho, "altura": fm.altura, "hoje": hoje, "base": ultima_base(db), "rp_ini": rp_ini, "rp_fim": rp_fim})


def planejar_quadro(request: Request, rev: int | None, de: str | None, ate: str | None, db: Session) -> HTMLResponse:
    """Quadro do período: fôrmas nas linhas, dias nas colunas; arrasta peça da lista (ou de outra célula) para fôrma x dia."""
    r = _rev(db, rev)
    hoje = datetime.now(plannix.BAHIA).date()      # servidor em UTC: depois das 21h na Bahia já seria amanhã
    d0 = _data(de) or hoje
    d1 = _data(ate) or (d0 + timedelta(days=13))
    if d1 < d0:
        d0, d1 = d1, d0
    d1 = min(d1, d0 + timedelta(days=44))
    dias = pl.dias_periodo(d0, d1)
    if r:
        pl.revalidar_forcados(db, r, hoje)
    q = pl.quadro(db, r, dias) if r else {"naves": [], "tot": {}, "vol": {}}
    falt = pl.faltantes(db, r) if r else []
    ac = pl.acumulado(db, r, dias, hoje) if r else None
    cods_q = [c for n in q["naves"] for l in n.get("linhas", []) for cel in l.get("cels", []) for g in cel["g"] for c in g.get("cods", [])]
    try:
        aco_cod = pl.acos_por_codigo(db, cods_q + [c for g in falt for c in g.get("codigos", [])])
    except Exception:       # cadastro de aço estranho não derruba o quadro
        aco_cod = {}
    from .estoque_aco import _ordem_nome, _ordem
    mats_aco = sorted({m for v in aco_cod.values() for m in v}, key=lambda m: _ordem(*_ordem_nome(m)))
    return tpl.TemplateResponse(request, "planejar_quadro.html", {"aco_cod": aco_cod, "mats_aco": mats_aco,
        "r": r, "revs": _revisoes(db), "de": d0, "ate": d1, "dias": dias, "q": q, "falt": falt, "hoje": hoje, "ac": ac, "reorg": pl.tem_reorg(r.id) if r else False, "sab_ok": pl.sabados_trabalhados(db),
        "feriados": pl.feriados(db), "msg": request.query_params.get("msg", "")[:300], "n_rasc": len(__import__("app.rascunhos", fromlist=["lista"]).lista(db)),
        "obras": sorted({g["obra"] for g in falt}), "produtos": sorted({g["produto"] for g in falt}),
        "DIAS": ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"], "base": ultima_base(db)})


def _materiais_args(db: Session, de: str, ate: str, base: str):
    from . import semana as sm
    hoje = pl.hoje_bahia()
    d0 = _data(de) or hoje
    d1 = _data(ate) or (d0 + timedelta(days=13))
    if base == "virtual":
        v = sm.gerar(db)
        if v and not de:
            d0, d1 = v.inicio, v.fim
        rev = v
    else:
        rev = pg.revisao_atual(db)
    return rev, min(d0, d1), max(d0, d1)


@app.get("/planejar/materiais", response_class=HTMLResponse)
def planejar_materiais(request: Request, de: str = "", ate: str = "", base: str = "principal", vista: str = "obra",
                       db: Session = Depends(get_db)):
    """Programação de materiais: necessidade bruta das peças programadas (a fazer) no período, pela ficha de cada peça."""
    from . import materiais as mt
    rev, d0, d1 = _materiais_args(db, de, ate, base)
    r = mt.calcular(db, rev, d0, d1) if rev else None
    fams = []
    if r:
        for m in r["materiais"]:
            if not fams or fams[-1][0] != m["familia"]:
                fams.append((m["familia"], []))
            fams[-1][1].append(m)
    return tpl.TemplateResponse(request, "planejar_materiais.html", {
        "r": r, "fams": fams, "rev": rev, "de": d0, "ate": d1, "base": base, "vista": vista if vista in ("obra", "material") else "obra", "SEM": ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]})


@app.get("/planejar/materiais/excel")
def planejar_materiais_excel(de: str = "", ate: str = "", base: str = "principal", db: Session = Depends(get_db)):
    from . import materiais as mt
    rev, d0, d1 = _materiais_args(db, de, ate, base)
    rev or _404()
    r = mt.calcular(db, rev, d0, d1)
    titulo = f"Programação de materiais · {d0:%d/%m} a {d1:%d/%m} · {'quadro da próxima semana' if base == 'virtual' else rev.nome}"
    return Response(mt.excel(r, titulo), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="Materiais_{d0:%d-%m}_a_{d1:%d-%m}.xlsx"'})


@app.get("/planejar/proxima", response_class=HTMLResponse)
def planejar_proxima(request: Request, msg: str = "", db: Session = Depends(get_db)):
    """Quadro virtual da próxima semana: recalculado a cada abertura a partir do plano principal e do que já foi feito."""
    from . import semana as sm
    v = sm.gerar(db)
    c = sm.config(db)
    if not v:
        return tpl.TemplateResponse(request, "planejar_proxima.html", {"v": None, "c": c, "msg": msg, "base": ultima_base(db)})
    dias = pl.dias_periodo(v.inicio, v.fim)
    return tpl.TemplateResponse(request, "planejar_proxima.html", {
        "v": v, "rel": v.relatorio or {}, "dias": dias, "q": pl.quadro(db, v, dias), "resumo": sm.resumo_semana(db, v, dias),
        "c": c, "msg": msg[:200], "pode": request.state.nivel_pagina >= 2, "sab_ok": pl.sabados_trabalhados(db),
        "DIAS": ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"], "base": ultima_base(db)})


@app.get("/planejar/proxima/excel")
def planejar_proxima_excel(db: Session = Depends(get_db)):
    from . import planilha_prog
    from . import semana as sm
    v = sm.gerar(db) or _404()
    return Response(planilha_prog.gerar(db, v, v.inicio), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="Programacao_Producao_{v.inicio:%d-%m}_a_{v.fim:%d-%m}.xlsx"'})


@app.post("/planejar/proxima/usar")
def planejar_proxima_usar(request: Request, db: Session = Depends(get_db)):
    """O quadro virtual vira um rascunho (cópia do oficial com a próxima semana trocada pelo quadro)."""
    from . import rascunhos as rc
    from . import semana as sm
    v = sm.gerar(db)
    if not v or not v.inicio:
        return RedirectResponse("/planejar/proxima", status_code=303)
    r = rc.copiar_oficial(db, _quem(request), v.inicio, v.fim)
    db.execute(delete(ItemProg).where(ItemProg.revisao_id == r.id, ItemProg.data >= v.inicio, ItemProg.data <= v.fim))
    for i in db.scalars(select(ItemProg).where(ItemProg.revisao_id == v.id, ItemProg.data >= v.inicio, ItemProg.data <= v.fim)):
        db.add(ItemProg(revisao_id=r.id, data=i.data, nave=i.nave, forma=i.forma, obra=i.obra, peca=i.peca, codigo=i.codigo,
                        produto=i.produto, secao=i.secao, comprimento=i.comprimento, qtd=i.qtd, volume=i.volume, tipo=i.tipo, obs=i.obs))
    r.nome = f"Rascunho · próxima semana {v.inicio:%d/%m} a {v.fim:%d/%m} (quadro virtual)"
    db.commit()
    return RedirectResponse(f"/planejar/rascunhos/{r.id}", status_code=303)


@app.post("/planejar/proxima/email")
def planejar_proxima_email(para: str = Form(""), teste_para: str = Form(""), acao: str = Form("salvar"), db: Session = Depends(get_db)):
    from . import semana as sm
    c = sm.config(db)
    c["para"], c["teste_para"] = sm.enderecos(para), ", ".join(sm.enderecos(teste_para))
    msg = f"Destinatários salvos: {len(c['para'])}."
    if acao == "teste":
        c["pedido_teste"] = True
        msg = "Teste pedido: sai pelo Outlook do notebook na próxima rodada (ou rode o rodar_agora.bat no notebook)."
    elif acao == "cancelar":
        c["pedido_teste"] = False
        msg = "Teste cancelado."
    sm.gravar_config(db, c)
    return RedirectResponse(f"/planejar/proxima?msg={quote(msg)}", status_code=303)


@app.post("/planejar/setup")
def planejar_setup(dados: dict = Body(...), db: Session = Depends(get_db)):
    """Período de setup/ajuste/manutenção da fôrma: vira premissa 'parar fôrma' (o quadro bloqueia e o
    replanejamento automático respeita)."""
    f = db.get(Forma, int(dados["forma"])) or _404()
    de, ate = _data(dados.get("de")), _data(dados.get("ate"))
    if not de or not ate or ate < de:
        return {"ok": False, "erro": "Informe o período (de e até)."}
    motivo = (dados.get("motivo") or "Setup").strip()[:30]
    obs = (dados.get("obs") or "").strip()[:200]
    pr = Premissa(tipo="parar_forma", forma=f.codigo, de=de, ate=ate, ativa=True,
                  obs=f"{motivo} da fôrma" + (f": {obs}" if obs else ""))
    db.add(pr)
    db.commit()
    return {"ok": True, "id": pr.id}


@app.post("/planejar/setup/remover")
def planejar_setup_remover(dados: dict = Body(...), db: Session = Depends(get_db)):
    pr = db.get(Premissa, int(dados["id"]))
    if pr and pr.tipo == "parar_forma":
        db.delete(pr)
        db.commit()
    return {"ok": True}


@app.post("/planejar/autopreencher")
def planejar_autopreencher(dados: dict = Body(...), db: Session = Depends(get_db)):
    r = db.get(RevisaoProg, int(dados["rev"])) or _404()
    if (b := _bloqueio_oficial(r)):
        return b
    d0, d1 = _data(dados.get("de")), _data(dados.get("ate"))
    if not d0 or not d1:
        return {"ok": False, "erro": "Período inválido."}
    so = {int(x) for x in dados.get("formas", []) if str(x).isdigit()} or None
    lote, df = _lote_e_dias(dados)
    return pl.autopreencher(db, r, pl.dias_periodo(min(d0, d1), max(d0, d1)), so, lote=lote, dias_forma=df,
                            pular_manuais=bool(dados.get("pular_manuais")))


def _lote_e_dias(dados: dict):
    """lote: junta várias chamadas num desfazer só. dias_forma: {id_forma: [datas]} em que a fôrma produz."""
    lote = dados.get("lote") if re.fullmatch(r"AUTO-[0-9a-f]{6}", str(dados.get("lote") or "")) else None
    df = {int(k): {d for d in (_data(x) for x in v) if d} for k, v in (dados.get("dias_forma") or {}).items() if str(k).isdigit()} or None
    return lote, df


@app.post("/planejar/trazer")
def planejar_trazer(dados: dict = Body(...), db: Session = Depends(get_db)):
    r = db.get(RevisaoProg, int(dados["rev"])) or _404()
    if (b := _bloqueio_oficial(r)):
        return b
    o = db.get(RevisaoProg, int(dados["origem"])) or _404()
    d0, d1 = _data(dados.get("de")), _data(dados.get("ate"))
    if not d0 or not d1 or o.id == r.id:
        return {"ok": False, "erro": "Escolha outra revisão e um período válido."}
    so = {int(x) for x in dados.get("formas", []) if str(x).isdigit()} or None
    lote, df = _lote_e_dias(dados)
    return pl.trazer_faltantes(db, r, o, pl.dias_periodo(min(d0, d1), max(d0, d1)), so, lote=lote, dias_forma=df)


@app.post("/planejar/tirar-sem-desenho")
def planejar_tirar_sem_desenho(dados: dict = Body(...), db: Session = Depends(get_db)):
    """Tira do autopreenchimento as peças sem desenho ou com desenho bloqueado no Autodoc."""
    r = db.get(RevisaoProg, int(dados["rev"])) or _404()
    if (b := _bloqueio_oficial(r)):
        return b
    fora = pl.tirar_auto_sem_desenho(db, r)
    return {"ok": True, "n": len(fora), "pecas": fora}


@app.post("/planejar/desfazer-auto")
def planejar_desfazer_auto(dados: dict = Body(...), db: Session = Depends(get_db)):
    r = db.get(RevisaoProg, int(dados["rev"])) or _404()
    if (b := _bloqueio_oficial(r)):
        return b
    return {"ok": True, "n": pl.desfazer_auto(db, r)}


@app.get("/quadro", response_class=HTMLResponse)
def quadro_tela(request: Request, db: Session = Depends(get_db)):
    """Quadro de atividades e notas compartilhado (PCP e gerência), com caneta para iPad."""
    from . import quadro as qd
    return tpl.TemplateResponse(request, "quadro_atividades.html", {"itens": qd.itens(db), "v": qd.versao(db), "CORES": qd.CORES,
                                                         "STATUS": qd.STATUS, "pode": request.state.nivel_pagina >= 2,
                                                         "base": ultima_base(db)})


@app.get("/quadro/itens")
def quadro_itens(db: Session = Depends(get_db)):
    from . import quadro as qd
    return {"v": qd.versao(db), "itens": qd.itens(db)}


@app.post("/quadro/salvar")
def quadro_salvar(request: Request, dados: dict = Body(...), db: Session = Depends(get_db)):
    from . import quadro as qd
    u = request.state.usuario
    item = qd.salvar(db, dados, (u.nome if u else "") or "")
    return {"ok": True, "item": item, "v": qd.versao(db)}


@app.post("/quadro/apagar")
def quadro_apagar(dados: dict = Body(...), db: Session = Depends(get_db)):
    from . import quadro as qd
    return {"ok": True, "n": qd.apagar(db, dados.get("ids") or []), "v": qd.versao(db)}


@app.get("/planejar/versao")
def planejar_versao(rev: int, db: Session = Depends(get_db)):
    """Assinatura do que a tela do planejamento mostra: muda quando o Plannix traz dado novo ou a revisão é alterada
    (em outra aba ou por outra pessoa) ou o dia vira. A tela compara a cada minuto e recarrega sozinha."""
    h = hashlib.sha1()
    for row in db.execute(select(ItemProg.id, ItemProg.data, ItemProg.forma, ItemProg.qtd)
                          .where(ItemProg.revisao_id == rev).order_by(ItemProg.id)):
        h.update(repr(tuple(row)).encode())
    h.update(f"{_cfg(db, 'sync_mudanca')}|{pl.hoje_bahia()}".encode())
    st = _sync_status(db)
    lido = st.get("pc_hora") or st.get("contato")
    mud = st.get("mudanca")
    return {"v": h.hexdigest()[:16], "base": ultima_base(db),
            "lido": lido.strftime("%d/%m %H:%M") if lido else "", "mudou": mud.strftime("%d/%m %H:%M") if mud else ""}


@app.post("/planejar/sabado")
def planejar_sabado(dados: dict = Body(...), db: Session = Depends(get_db)):
    """Marca ou desmarca um sábado como dia de produção. Sábado não marcado fica sem produção no autopreenchimento."""
    d = _data(dados.get("dia"))
    if not d or d.weekday() != 5:
        return {"ok": False, "erro": "Escolha um sábado."}
    sab = pl.sabados_trabalhados(db)
    sab = (sab | {d}) if dados.get("trabalha") else (sab - {d})
    _cfg_grava(db, "sabados_trabalhados", json.dumps(sorted(x.isoformat() for x in sab)))
    db.commit()
    return {"ok": True, "sabados": sorted(x.isoformat() for x in sab)}


@app.post("/planejar/reorganizar")
def planejar_reorganizar(dados: dict = Body(...), db: Session = Depends(get_db)):
    """Recoloca as peças a fazer do período na fôrma que faz mais sentido (com desfazer)."""
    r = db.get(RevisaoProg, int(dados["rev"])) or _404()
    if (b := _bloqueio_oficial(r)):
        return b
    de, ate = _data(dados.get("de")), _data(dados.get("ate"))
    if not de or not ate:
        return {"ok": False, "erro": "Informe o período."}
    return pl.reorganizar(db, r, pl.dias_periodo(de, ate), datetime.now(plannix.BAHIA).date())


@app.post("/planejar/desfazer-reorganizar")
def planejar_desfazer_reorganizar(dados: dict = Body(...), db: Session = Depends(get_db)):
    r = db.get(RevisaoProg, int(dados["rev"])) or _404()
    if (b := _bloqueio_oficial(r)):
        return b
    return {"ok": True, "n": pl.desfazer_reorg(db, r)}


@app.get("/planejar/exportar")
def planejar_exportar(rev: int, de: str, ate: str = "", db: Session = Depends(get_db)):
    """A revisão em edição na planilha padrão (Rev03), a partir do início do período do quadro."""
    from . import planilha_prog
    r = db.get(RevisaoProg, rev) or _404()
    ini = _data(de) or date.today()
    nome = f"Programacao_Producao_{ini:%d-%m}_a_{(r.fim or ini):%d-%m}.xlsx"
    return Response(planilha_prog.gerar(db, r, ini), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})


@app.get("/planejar/plannix")
def planejar_plannix(rev: int, de: str, ate: str = "", db: Session = Depends(get_db)):
    """Programação do período no modelo de importação do Plannix (uma aba, cabeçalho na linha 1)."""
    from . import planilha_prog
    r = db.get(RevisaoProg, rev) or _404()
    ini, fim = _data(de) or date.today(), _data(ate)
    conteudo, _, _ = planilha_prog.gerar_upload(db, r, ini, fim)
    nome = f"INTEGRACAO_PROGRAMACAO_FABRICA_{ini:%d-%m}_a_{(fim or r.fim or ini):%d-%m}.xlsx"
    return Response(conteudo, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})


@app.get("/formas/subformas", response_class=HTMLResponse)
def formas_subformas(request: Request, db: Session = Depends(get_db)):
    from . import subformas as sf
    linhas = sf.tabela(db)
    apr = sf.aprendidas(db)
    return tpl.TemplateResponse(request, "subformas.html", {"linhas": linhas, "todas": apr["todas"], "info": apr["info"],
                                                            "banco": json.loads(_cfg(db, "subformas_banco") or "null"),
                                                            "erro": json.loads(_cfg(db, "subformas_erro") or "null"),
                                                            "flash": request.session.pop("flash", None), "pode": request.state.nivel_pagina >= 2})


@app.post("/formas/subformas/salvar")
async def formas_subformas_gravar(request: Request, db: Session = Depends(get_db)):
    from . import subformas as sf
    f = await request.form()
    mapa = {k[3:]: str(v) for k, v in f.multi_items() if k.startswith("sf_")}
    sf.gravar(db, mapa)
    db.commit()
    _flash(request, f"Subformas salvas: {sum(1 for v in mapa.values() if v.strip())} fixada(s).")
    return RedirectResponse("/formas/subformas", status_code=303)


@app.post("/planejar/mover")
def planejar_mover(dados: dict = Body(...), db: Session = Depends(get_db)):
    r = db.get(RevisaoProg, int(dados["rev"])) or _404()
    if (b := _bloqueio_oficial(r)):
        return b
    f = db.get(Forma, int(dados["forma"])) or _404()
    d = _data(dados.get("dia")) or _404()
    return pl.mover(db, r, [int(x) for x in dados.get("ids", [])][:500], f, d, bool(dados.get("forcar")))


@app.post("/planejar/alocar")
def planejar_alocar(dados: dict = Body(...), db: Session = Depends(get_db)):
    r = db.get(RevisaoProg, int(dados["rev"])) or _404()
    if (b := _bloqueio_oficial(r)):
        return b
    f = db.get(Forma, int(dados["forma"])) or _404()
    d = _data(dados.get("dia")) or _404()
    cods = [str(c) for c in dados.get("codigos", [])][:500]
    return pl.alocar(db, r, f, d, cods, bool(dados.get("forcar")))


def _bloqueio_oficial(r: RevisaoProg | None):
    """O plano oficial só muda por aprovação de um rascunho (Planejar > Rascunhos)."""
    if r is not None and not r.rascunho:
        msg = "O plano oficial não se edita direto: ajuste num rascunho e aprove o período em Rascunhos."
        return {"ok": False, "erro": msg, "problemas": [msg], "pode_forcar": False}
    return None


@app.post("/planejar/remover")
def planejar_remover(dados: dict = Body(...), db: Session = Depends(get_db)):
    ids = [int(x) for x in dados.get("ids", [])]
    revs = {rid for (rid,) in db.execute(select(ItemProg.revisao_id).where(ItemProg.id.in_(ids or [0])).distinct())}
    for rid in revs:
        if (b := _bloqueio_oficial(db.get(RevisaoProg, rid))):
            return b
    n = 0
    for it in db.scalars(select(ItemProg).where(ItemProg.id.in_(ids))):
        db.delete(it)
        n += 1
    db.commit()
    return {"ok": True, "n": n}


@app.post("/planejar/revisao")
def planejar_revisao(rev: str = Form(""), dia: str = Form(""), modo: str = Form("copia"), db: Session = Depends(get_db)):
    """Novo rascunho: cópia de uma revisão (normalmente o oficial) ou vazio. Só vale depois de aprovado."""
    agora = datetime.now(plannix.BAHIA)
    if modo == "copia" and rev:
        r = db.get(RevisaoProg, int(rev)) or _404()
        nova = pl.copiar_revisao(db, r, f"Rascunho {agora:%d/%m %H:%M} (cópia de {r.nome})", rascunho=True)
    else:
        d = _data(dia) or date.today()
        nova = RevisaoProg(nome=f"Rascunho vazio {agora:%d/%m %H:%M}", inicio=d, fim=d, rascunho=True)
        db.add(nova)
        db.commit()
    return RedirectResponse(f"/planejar?rev={nova.id}&dia={dia}", status_code=303)


@app.get("/planejar/premissas", response_class=HTMLResponse)
def premissas_tela(request: Request, db: Session = Depends(get_db)):
    pm.semear(db)
    prs = db.scalars(select(Premissa).order_by(Premissa.ativa.desc(), Premissa.tipo, Premissa.id)).all()
    formas = sorted({(f.codigo, f.nome_completo) for f in db.scalars(select(Forma))})
    obras = [o.nome for o in db.scalars(select(Obra).order_by(Obra.nome))]
    return tpl.TemplateResponse(request, "premissas.html", {"prs": prs, "TIPOS": pm.TIPOS, "FIXAS": pm.REGRAS_FIXAS, "formas": formas,
                                                            "obras": obras, "base": ultima_base(db)})


@app.post("/planejar/premissas")
def premissas_salvar(pid: str = Form(""), acao: str = Form("salvar"), tipo: str = Form("excluir"), obra: str = Form(""),
                     pecas: str = Form(""), produto: str = Form(""), secoes: str = Form(""), forma: str = Form(""),
                     de: str = Form(""), ate: str = Form(""), volume: str = Form(""), limite: str = Form(""), obs: str = Form(""),
                     db: Session = Depends(get_db)):
    pr = db.get(Premissa, int(pid)) if pid.isdigit() else None
    if acao == "excluir" and pr:
        db.delete(pr)
    elif acao == "alternar" and pr:
        pr.ativa = not pr.ativa
    else:
        if tipo not in pm.TIPOS:
            raise HTTPException(400, "Tipo inválido.")
        pr = pr or Premissa()
        pr.tipo, pr.obra, pr.pecas, pr.produto = tipo, obra.strip()[:80], pecas.strip()[:300], produto.strip().upper()[:40]
        pr.secoes, pr.forma, pr.obs = secoes.strip()[:120], forma.strip()[:30], obs.strip()[:300]
        pr.de, pr.ate, pr.volume = _data(de), _data(ate), _num(volume)
        pr.limite = int(limite) if limite.strip().isdigit() else None
        db.add(pr)
    db.commit()
    return RedirectResponse("/planejar/premissas", status_code=303)


@app.post("/planejar/replanejar")
def planejar_replanejar(rev: int = Form(...), inicio: str = Form(...), fim: str = Form(...), db: Session = Depends(get_db)):
    base = db.get(RevisaoProg, rev) or _404()
    ini, fi = _data(inicio), _data(fim)
    if not ini or not fi or fi < ini or (fi - ini).days > 90:
        raise HTTPException(400, "Período inválido (até 90 dias).")
    nova = rp.replanejar(db, base, ini, fi)
    return RedirectResponse(f"/planejar/replanejamento/{nova.id}", status_code=303)


@app.get("/planejar/replanejamento/{rid}", response_class=HTMLResponse)
def replanejamento_ver(request: Request, rid: int, db: Session = Depends(get_db)):
    r = db.get(RevisaoProg, rid) or _404()
    rel = r.relatorio or {}
    ini = _data(rel.get("inicio")) or r.inicio
    itens = [i for i in r.itens if i.data >= ini]
    por_dia = defaultdict(lambda: defaultdict(lambda: [0, 0.0]))
    for i in itens:
        x = por_dia[i.data][i.nave]
        x[0] += i.qtd or 1
        x[1] += i.volume or 0
    tot_dia = {d: sum(v[1] for v in n.values()) for d, n in por_dia.items()}
    prot = rp.protensao_dos_itens(db, [i for i in itens if i.nave == "N2"])
    prot_dia = defaultdict(set)
    for i in itens:
        if i.nave == "N2" and prot.get(i.codigo or "", {}).get("txt"):
            prot_dia[i.data].add(prot[i.codigo]["txt"])
    return tpl.TemplateResponse(request, "replanejamento.html", {"r": r, "rel": rel, "ini": ini, "por_dia": dict(sorted(por_dia.items())),
                                                                 "tot_dia": tot_dia, "prot_dia": prot_dia,
                                                                 "base": ultima_base(db)})


@app.get("/planejar/replanejamento/{rid}/planilha")
def replanejamento_planilha(rid: int, db: Session = Depends(get_db)):
    r = db.get(RevisaoProg, rid) or _404()
    ini = _data((r.relatorio or {}).get("inicio")) or r.inicio
    nome = f"Programacao_Producao_{ini:%d-%m}_a_{r.fim:%d-%m}_replanejada.xlsx"
    from . import planilha_prog
    return Response(planilha_prog.gerar(db, r, ini), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})


@app.post("/planejar/replanejamento/{rid}/publicar")
def replanejamento_publicar(rid: int, db: Session = Depends(get_db)):
    """Publicar agora é aprovar um período do rascunho (Rascunhos)."""
    db.get(RevisaoProg, rid) or _404()
    return RedirectResponse(f"/planejar/rascunhos/{rid}", status_code=303)


@app.get("/planejar/forma/{fid}", response_class=HTMLResponse)
def planejar_forma(request: Request, fid: int, rev: int, dia: str, db: Session = Depends(get_db)):
    f = db.get(Forma, fid) or _404()
    r = db.get(RevisaoProg, rev) or _404()
    d = _data(dia) or _404()
    por, _ = pl.itens_por_forma(db, r, d, [f])
    itens = sorted(por.get(f.id, []), key=lambda i: (i.obra, chave_natural(i.peca)))
    return tpl.TemplateResponse(request, "_planejar_forma.html", {"f": f, "d": d, "itens": itens, "cap": pl.capacidade(f, d),
                                                                  "uso": pl.uso(f, itens)})


# ---------------------------------------------------------------- armação (lista D-1 do armador)
def _grupos_armacao(itens, sit, incluidos=frozenset()):
    grupos = {}
    for i in itens:
        g = grupos.setdefault((i.nave, i.forma), [])
        g.append({"i": i, "s": sit[i.id], "novo": i.id in incluidos})
    return grupos


@app.get("/armacao", response_class=HTMLResponse)
def armacao_tela(request: Request, dia: str | None = None, rev: int | None = None, db: Session = Depends(get_db)):
    r = _rev(db, rev)
    d = _data(dia) or arm.proximo_dia_util(date.today())
    itens = arm.itens_do_dia(db, r, d) if r else []
    sit = arm.situacao(db, itens)
    dv = arm.ultima_divulgacao(db, d)
    incluidos, retirados = arm.diferencas(dv, itens)
    pecas = sum(i.qtd for i in itens)
    armadas = sum(i.qtd for i in itens if sit[i.id]["armado"])
    por_nave = {}
    for i in itens:
        x = por_nave.setdefault(i.nave, [0, 0])
        x[0] += i.qtd
        x[1] += i.qtd if sit[i.id]["armado"] else 0
    dias = sorted({date.today() + timedelta(days=k) for k in range(-2, 8)} | {d})
    dias = [x for x in dias if x.weekday() != 6]
    # aço por item (cadastro de peças): kg passivo e protensão
    idx = cad.indice(db)
    cods = [i.codigo for i in itens if i.codigo]
    pecas_cod = {p.codigo: p for p in db.scalars(select(Peca).where(Peca.codigo.in_(cods)))} if cods else {}
    aco, bit_dia, sem_cad = {}, {}, 0
    for i in itens:
        pc = pecas_cod.get(i.codigo)
        c = cad.de_peca(idx, pc) if pc else None
        if c:
            aco[i.id] = {"kg": (c.aco_passivo or 0) * i.qtd, "prot": c.protensao, "cid": c.id, "e2": c.segunda_etapa}
            for b, kg in (c.bitolas or {}).items():
                bit_dia[b] = bit_dia.get(b, 0) + kg * i.qtd
        else:
            sem_cad += i.qtd
    esquema = request.headers.get("x-forwarded-proto", request.url.scheme)   # Railway entrega HTTPS pelo proxy
    link = f"{esquema}://{request.url.netloc}/armador/{arm.token_armador()}"
    return tpl.TemplateResponse(request, "armacao.html", {
        "r": r, "revs": _revisoes(db), "d": d, "dias": dias, "grupos": _grupos_armacao(itens, sit, incluidos), "pecas": pecas,
        "armadas": armadas, "por_nave": dict(sorted(por_nave.items())), "dv": dv, "incluidos": incluidos, "retirados": retirados,
        "link": link, "hoje": date.today(), "aco": aco, "bit_dia": dict(sorted(bit_dia.items(), key=lambda kv: float(kv[0]))),
        "sem_cad": sem_cad, "base": ultima_base(db)})


@app.post("/armacao/marcar")
def armacao_marcar(dados: dict = Body(...), db: Session = Depends(get_db)):
    n = arm.marcar(db, [str(c) for c in dados.get("codigos", []) if c], [int(x) for x in dados.get("item_ids", [])], bool(dados.get("armado")))
    return {"ok": True, "n": n}


@app.post("/armacao/divulgar")
def armacao_divulgar(dia: str = Form(...), rev: str = Form(""), db: Session = Depends(get_db)):
    r = _rev(db, int(rev) if rev else None) or _404()
    d = _data(dia) or _404()
    arm.divulgar(db, r, d)
    return RedirectResponse(f"/armacao?dia={d}&rev={r.id}&divulgado=1", status_code=303)


@app.get("/armador/{token}", response_class=HTMLResponse)
def armador(request: Request, token: str, db: Session = Depends(get_db)):
    if not hmac.compare_digest(token, arm.token_armador()):
        raise HTTPException(404)
    hoje = date.today()
    listas = []
    for d in sorted({x for (x,) in db.execute(select(Divulgacao.dia).where(Divulgacao.dia >= hoje))})[:3]:
        dv = arm.ultima_divulgacao(db, d)
        sit = arm.situacao(db, dv.itens)
        grupos = {}
        for x in sorted(dv.itens, key=lambda x: (x["nave"], x["forma"], x["obra"], chave_natural(x["peca"]))):
            grupos.setdefault((x["nave"], x["forma"]), []).append({"x": x, "s": sit[x["id"]]})
        listas.append({"d": d, "dv": dv, "grupos": grupos, "pecas": sum(x["qtd"] for x in dv.itens),
                       "armadas": sum(x["qtd"] for x in dv.itens if sit[x["id"]]["armado"])})
    return tpl.TemplateResponse(request, "armador.html", {"listas": listas, "hoje": hoje})


# ---------------------------------------------------------------- minha conta, usuários e perfis
@app.get("/conta", response_class=HTMLResponse)
def conta(request: Request):
    return tpl.TemplateResponse(request, "conta.html", {"erro": None, "ok": None, "base": ""})


@app.post("/conta", response_class=HTMLResponse)
def conta_salvar(request: Request, atual: str = Form(...), nova: str = Form(...), repete: str = Form(...), db: Session = Depends(get_db)):
    u = db.get(Usuario, request.session.get("uid")) if request.session.get("uid") else None
    erro = None
    if not u:
        return RedirectResponse("/login", status_code=303)
    if not acesso.confere(atual, u.senha_hash):
        erro = "Senha atual incorreta."
    elif len(nova) < 8:
        erro = "A nova senha precisa ter pelo menos 8 caracteres."
    elif nova != repete:
        erro = "A confirmação não bate com a nova senha."
    elif nova == atual:
        erro = "A nova senha tem que ser diferente da atual."
    if erro:
        return tpl.TemplateResponse(request, "conta.html", {"erro": erro, "ok": None, "base": ""}, status_code=400)
    u.senha_hash, u.trocar_senha = acesso.gerar_hash(nova), False
    db.commit()
    request.state.usuario.trocar = False
    return tpl.TemplateResponse(request, "conta.html", {"erro": None, "ok": "Senha alterada.", "base": ""})


def _flash(request: Request, msg: str) -> None:
    request.session["flash"] = msg


@app.get("/usuarios", response_class=HTMLResponse)
def usuarios_tela(request: Request, db: Session = Depends(get_db)):
    flash = request.session.pop("flash", None)
    return tpl.TemplateResponse(request, "usuarios.html", {
        "usuarios": list(db.scalars(select(Usuario).order_by(Usuario.ativo.desc(), Usuario.login))),
        "perfis": list(db.scalars(select(Perfil).order_by(Perfil.sistema.desc(), Perfil.nome))),
        "modulos": acesso.MODULOS, "flash": flash,
        "log": list(db.scalars(select(Auditoria).order_by(Auditoria.quando.desc()).limit(80))), "base": ultima_base(db)})


def _admins_ativos(db: Session) -> int:
    return len([u for u in db.scalars(select(Usuario).where(Usuario.ativo.is_(True))) if u.perfil.sistema])


@app.post("/usuarios/novo")
def usuario_novo(request: Request, login: str = Form(...), nome: str = Form(""), perfil_id: int = Form(...), db: Session = Depends(get_db)):
    login = re.sub(r"[^a-z0-9._@-]", "", login.strip().lower())[:60]
    if not login:
        _flash(request, "Erro: informe um login (letras, números, ponto, hífen).")
    elif db.scalar(select(Usuario.id).where(Usuario.login == login)):
        _flash(request, f"Erro: já existe o usuário {login}.")
    elif not db.get(Perfil, perfil_id):
        _flash(request, "Erro: perfil inválido.")
    else:
        prov = acesso.senha_provisoria()
        db.add(Usuario(login=login, nome=nome.strip()[:120], senha_hash=acesso.gerar_hash(prov), perfil_id=perfil_id, trocar_senha=True))
        db.commit()
        _flash(request, f"Usuário {login} criado. Senha provisória: {prov} (aparece só agora; no primeiro acesso a pessoa troca).")
    return RedirectResponse("/usuarios", status_code=303)


@app.post("/usuarios/{uid}")
def usuario_editar(request: Request, uid: int, perfil_id: int = Form(...), ativo: str = Form(""), nome: str = Form(""),
                   db: Session = Depends(get_db)):
    u = db.get(Usuario, uid) or _404()
    novo_perfil = db.get(Perfil, perfil_id) or _404()
    ficaria_admin = novo_perfil.sistema and bool(ativo)
    if u.perfil.sistema and u.ativo and not ficaria_admin and _admins_ativos(db) <= 1:
        _flash(request, "Erro: precisa ficar pelo menos um administrador ativo.")
        return RedirectResponse("/usuarios", status_code=303)
    if u.id == request.session.get("uid") and not ativo:
        _flash(request, "Erro: você não pode desativar o seu próprio usuário.")
        return RedirectResponse("/usuarios", status_code=303)
    u.perfil_id, u.ativo, u.nome = perfil_id, bool(ativo), nome.strip()[:120] or u.nome
    db.commit()
    _flash(request, f"Usuário {u.login} atualizado.")
    return RedirectResponse("/usuarios", status_code=303)


@app.post("/usuarios/{uid}/senha")
def usuario_senha(request: Request, uid: int, db: Session = Depends(get_db)):
    u = db.get(Usuario, uid) or _404()
    prov = acesso.senha_provisoria()
    u.senha_hash, u.trocar_senha = acesso.gerar_hash(prov), True
    db.commit()
    _flash(request, f"Nova senha provisória de {u.login}: {prov} (aparece só agora; no próximo acesso a pessoa troca).")
    return RedirectResponse("/usuarios", status_code=303)


@app.post("/perfis/novo")
def perfil_novo(request: Request, nome: str = Form(...), base_id: int = Form(0), db: Session = Depends(get_db)):
    nome = nome.strip()[:60]
    if not nome or db.scalar(select(Perfil.id).where(Perfil.nome == nome)):
        _flash(request, "Erro: nome de perfil vazio ou repetido.")
        return RedirectResponse("/usuarios", status_code=303)
    base_p = db.get(Perfil, base_id) if base_id else None
    perms = dict(base_p.permissoes) if base_p and not base_p.sistema else {m: "ver" for m in acesso.MODULOS}
    perms["usuarios"] = "nenhum" if not (base_p and base_p.sistema) else perms.get("usuarios", "nenhum")
    db.add(Perfil(nome=nome, permissoes=perms))
    db.commit()
    _flash(request, f"Perfil {nome} criado. Ajuste os módulos na tabela.")
    return RedirectResponse("/usuarios#perfis", status_code=303)


@app.post("/perfis/{pid}")
async def perfil_salvar(request: Request, pid: int, db: Session = Depends(get_db)):
    p = db.get(Perfil, pid) or _404()
    if p.sistema:
        _flash(request, "O perfil Administrador tem acesso a tudo e não muda.")
        return RedirectResponse("/usuarios#perfis", status_code=303)
    fd = await request.form()
    p.permissoes = {m: (fd.get(f"m_{m}") if fd.get(f"m_{m}") in acesso.NIVEIS else "nenhum") for m in acesso.MODULOS}
    db.commit()
    _flash(request, f"Perfil {p.nome} salvo.")
    return RedirectResponse("/usuarios#perfis", status_code=303)


@app.post("/perfis/{pid}/excluir")
def perfil_excluir(request: Request, pid: int, db: Session = Depends(get_db)):
    p = db.get(Perfil, pid) or _404()
    if p.sistema or p.usuarios:
        _flash(request, "Erro: só dá para excluir perfil sem usuários (e o Administrador não sai).")
    else:
        db.delete(p)
        db.commit()
        _flash(request, f"Perfil {p.nome} excluído.")
    return RedirectResponse("/usuarios#perfis", status_code=303)


# ---------------------------------------------------------------- cadastro de peças (pranchas de detalhamento)
@app.get("/pecas", response_class=HTMLResponse)
def pecas_modulo(request: Request, db: Session = Depends(get_db)):
    """Características de todas as peças: um tipo por linha (obra + nome + etapa), dados do Plannix
    completados pelo cadastro lido das pranchas."""
    if request.query_params.get("visao") != "detalhe":
        return tpl.TemplateResponse(request, "pecas_lista.html", {**ptab.lista(db, request.query_params), "base": ultima_base(db)})
    d = ptab.montar(db, request.query_params)
    obras = d["obras"]
    sel = next((o for o in obras.values() if o.nome == d["f"]["obra"]), None)
    recente = lambda st: (datetime.now() - st.get("em", datetime.min)).total_seconds() < 3 * 3600
    lendo = [(obras[oid], st) for oid, st in cad.ANDAMENTO.items()
             if oid in obras and (st["feitos"] < st["total"] or (sel and oid == sel.id) or (not sel and recente(st)))]
    LIMITE = 800
    return tpl.TemplateResponse(request, "pecas.html", {
        **d, "linhas": d["linhas"][:LIMITE], "cortadas": max(0, len(d["linhas"]) - LIMITE), "base": ultima_base(db),
        "obras": sorted(obras.values(), key=lambda o: o.nome), "obras_map": obras, "sel": sel, "lendo": lendo,
        "rodando": any(st["feitos"] < st["total"] for _, st in lendo), "qs": request.url.query,
        "flash": request.session.pop("flash", None)})


@app.get("/pecas/ficha")
def pecas_ficha(obra: int, peca: str, db: Session = Depends(get_db)):
    """Da lista de peças (um tipo por linha) para a ficha: a primeira unidade ainda não fabricada, senão a primeira."""
    us = list(db.scalars(select(Peca).where(Peca.obra_id == obra, Peca.peca == peca).order_by(Peca.fabricada, Peca.codigo)))
    if not us:
        _404()
    return RedirectResponse(f"/ficha/{quote(us[0].codigo)}", status_code=303)


def _ficha_ctx(request: Request, db: Session, codigo: str, msg: str = "") -> HTMLResponse:
    from . import ficha as fch
    ctx = fch.montar(db, codigo)
    if not ctx:
        _404()
    u = request.state.usuario
    pode = getattr(request.state, "nivel_pagina", 2) >= 2
    pode_qtd = pode and (u is None or u.admin or u.perfil in ("PCP", "Administrador"))
    return tpl.TemplateResponse(request, "ficha.html", {**ctx, "pode": pode, "pode_qtd": pode_qtd, "msg": msg,
                                                        "agora": datetime.now(plannix.BAHIA).strftime("%d/%m/%Y %H:%M"),
                                                        "base": ultima_base(db)})


@app.get("/ficha/{codigo}", response_class=HTMLResponse)
def ficha_ver(request: Request, codigo: str, db: Session = Depends(get_db)):
    """Ficha de fabricação da unidade (formulário para PCP e fábrica; imprime em A4)."""
    return _ficha_ctx(request, db, codigo, (request.query_params.get("msg") or "")[:200])


@app.post("/ficha/{codigo}")
async def ficha_salvar(request: Request, codigo: str, db: Session = Depends(get_db)):
    """Grava e volta para a ficha (GET), já no item incluído, se houver: recarregar a página não grava de novo."""
    from . import ficha as fch
    if not db.scalar(select(Peca).where(Peca.codigo == codigo)):
        _404()
    u = request.state.usuario
    pode_qtd = u is None or u.admin or u.perfil in ("PCP", "Administrador")
    form = await request.form()
    f = fch.salvar(db, codigo, form, (u.nome if u else "PCP"), pode_qtd, pode_incluir=True)
    msg, ancora = "Ficha salva.", ""
    if not (form.get("novo_item") or "").strip() and ((form.get("novo_onde") or "").strip() or (form.get("novo_qtd") or "").strip()):
        msg = "Ficha salva, mas o item a mais não entrou: faltou escrever o nome do item."
    inc = getattr(f, "incluido_agora", None)
    if inc:
        esc = "todas as unidades" if inc[2] == "todas" else "só esta unidade"
        msg = f"Incluído: {inc[0]} em {inc[1]} ({esc})."
        ancora = "#" + fch.ancora(inc[0])
    return RedirectResponse(f"/ficha/{quote(codigo)}?msg={quote(msg)}{ancora}", status_code=303)


@app.get("/pecas/pdf")
def pecas_pdf(request: Request, db: Session = Depends(get_db)):
    """A lista de peças filtrada, em PDF."""
    d = ptab.lista(db, request.query_params)
    nome = "pecas" + (f"_{d['f']['obra']}" if d["f"]["obra"] else "") + f"_{date.today():%d-%m-%Y}.pdf"
    nome = re.sub(r"[^\w.\-]+", "_", unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode())
    return Response(ptab.pdf_lista(d, ultima_base(db)), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{nome}"'})


@app.get("/pecas/excel")
def pecas_excel(request: Request, db: Session = Depends(get_db)):
    """A lista de peças filtrada em Excel, com colunas para comentário, responsável e prazo."""
    d = ptab.lista(db, request.query_params)
    rot = {"pendencia": "sem_desenho_e_bloqueadas", "sem": "sem_desenho", "bloqueado": "bloqueadas", "parcial": "bloqueadas_parcialmente"}
    nome = "pecas" + (f"_{rot.get(d['f']['ad'], d['f']['ad'])}" if d["f"]["ad"] else "") + (f"_{d['f']['obra']}" if d["f"]["obra"] else "") + f"_{date.today():%d-%m-%Y}.xlsx"
    nome = re.sub(r"[^\w.\-]+", "_", unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode())
    return Response(ptab.excel_lista(db, d, ultima_base(db)), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})


@app.get("/pecas/planilha")
def pecas_planilha(request: Request, db: Session = Depends(get_db)):
    d = ptab.montar(db, request.query_params)
    nome = "pecas" + (f"_{d['f']['obra']}" if d["f"]["obra"] else "") + f"_{date.today():%d-%m-%Y}.xlsx"
    nome = re.sub(r"[^\w.\-]+", "_", unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode())
    return Response(ptab.planilha(d), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})


def _pecas_url(o: Obra) -> str:
    return f"/pecas?visao=detalhe&obra={quote(o.nome)}"


@app.get("/obras/{obra_id}/pecas")
def cadastro_tela(obra_id: int, db: Session = Depends(get_db)):
    """Atalho antigo: o cadastro de peças agora vive no módulo Peças."""
    o = db.get(Obra, obra_id) or _404()
    return RedirectResponse(_pecas_url(o), status_code=303)


async def _receber_pranchas(request: Request, o: Obra, arquivo: list[UploadFile]):
    dados = [((a.filename or "x.pdf"), await a.read()) for a in arquivo if a.filename]
    try:
        lote = cad.guardar(o, dados)
    except zipfile.BadZipFile:
        lote = []
    if not lote:
        _flash(request, "Erro: nenhum PDF encontrado nos arquivos enviados.")
        return RedirectResponse(_pecas_url(o) + "#enviar", status_code=303)
    st = cad.ANDAMENTO.get(o.id)
    if not st or st["feitos"] >= st["total"]:
        cad.ANDAMENTO[o.id] = st = {"total": 0, "feitos": 0, "msgs": [], "em": datetime.now()}
    st["total"] += len(lote)
    _ocr_fila.submit(cad.processar, o.id, lote)
    _flash(request, f"{o.nome}: {len(lote)} prancha(s) recebida(s). A leitura roda em segundo plano: as com texto saem na hora, "
                    f"as desenhadas levam uns 20 segundos cada.")
    return RedirectResponse(_pecas_url(o), status_code=303)


@app.post("/pecas/reler")
def pecas_reler(request: Request, obra_id: int = Form(0), todas: str = Form(""), db: Session = Depends(get_db)):
    """Lê de novo as pranchas que não se ligaram a nenhuma peça (útil depois de melhorar o leitor ou de importar
    um 'all data' novo). Com 'todas', relê também as já cadastradas da obra (perde correções feitas à mão)."""
    if todas and obra_id:
        alvo = list(db.scalars(select(CadastroPeca).where(CadastroPeca.obra_id == obra_id)))
    else:
        alvo = ptab.montar(db, {"obra": db.get(Obra, obra_id).nome} if obra_id else {})["orfaos"]
    por_obra: dict[int, list] = {}
    vistos = set()
    for c in alvo:
        caminho = DATA_DIR / c.arquivo if c.arquivo else None
        if caminho and caminho.exists():
            if c.arquivo not in vistos:   # prancha de peças iguais: um arquivo, vários cadastros
                vistos.add(c.arquivo)
                por_obra.setdefault(c.obra_id, []).append((c.nome_arquivo or caminho.name, caminho))
            db.delete(c)
    db.commit()
    for oid, lote in por_obra.items():
        st = cad.ANDAMENTO.get(oid)
        if not st or st["feitos"] >= st["total"]:
            cad.ANDAMENTO[oid] = st = {"total": 0, "feitos": 0, "msgs": [], "em": datetime.now()}
        st["total"] += len(lote)
        _ocr_fila.submit(cad.processar, oid, lote)
    n = sum(len(v) for v in por_obra.values())
    _flash(request, f"{n} prancha(s) sendo lida(s) de novo." if n else "Nenhuma prancha para reler.")
    o = db.get(Obra, obra_id) if obra_id else None
    return RedirectResponse(_pecas_url(o) if o else "/pecas", status_code=303)


@app.post("/pecas/pranchas")
async def pecas_enviar(request: Request, obra_id: int = Form(...), arquivo: list[UploadFile] = File(...), db: Session = Depends(get_db)):
    return await _receber_pranchas(request, db.get(Obra, obra_id) or _404(), arquivo)


@app.post("/obras/{obra_id}/pranchas")
async def cadastro_enviar(request: Request, obra_id: int, arquivo: list[UploadFile] = File(...), db: Session = Depends(get_db)):
    return await _receber_pranchas(request, db.get(Obra, obra_id) or _404(), arquivo)


@app.get("/cadastro/{cid}", response_class=HTMLResponse)
def cadastro_detalhe(request: Request, cid: int, db: Session = Depends(get_db)):
    c = db.get(CadastroPeca, cid) or _404()
    idx = cad.indice(db, [c.obra_id])
    unidades = sorted((p for p in db.scalars(select(Peca).where(Peca.obra_id == c.obra_id)) if cad.de_peca(idx, p) is c),
                      key=lambda p: (p.item, p.codigo))
    return tpl.TemplateResponse(request, "cadastro_peca.html", {"c": c, "unidades": unidades, "flash": request.session.pop("flash", None),
                                                                 "base": ultima_base(db)})


@app.post("/cadastro/{cid}")
async def cadastro_salvar(request: Request, cid: int, db: Session = Depends(get_db)):
    c = db.get(CadastroPeca, cid) or _404()
    fd = await request.form()
    num = lambda k: _num(str(fd.get(k, "") or ""))
    c.quantidade, c.volume_un, c.fck = num("quantidade"), num("volume_un"), num("fck")
    c.aco_passivo, c.aco_ativo = num("aco_passivo"), num("aco_ativo")
    n = num("cordoalhas")
    c.cordoalhas = int(n) if n else None
    c.cord_diam = str(fd.get("cord_diam", "") or "").strip()[:20]
    c.forca = num("forca")
    c.icamento = str(fd.get("icamento", "") or "").strip()[:120]
    c.neoprene = str(fd.get("neoprene", "") or "").strip()[:120]
    e2 = str(fd.get("etapa2", "") or "")
    c.etapa2 = e2 if e2 in ("sim", "nao") else ""
    c.etapa2_obs = str(fd.get("etapa2_obs", "") or "").strip()[:120]
    if fd.get("conferido"):
        c.situacao = "conferido"
    elif c.situacao == "conferido":
        c.situacao = "revisar" if c.alertas else "ok"
    c.atualizado_em = datetime.now()
    db.commit()
    _flash(request, f"{c.peca} salva.")
    return RedirectResponse(f"/cadastro/{c.id}", status_code=303)


@app.get("/cadastro/{cid}/pdf")
def cadastro_pdf(cid: int, db: Session = Depends(get_db)):
    c = db.get(CadastroPeca, cid) or _404()
    caminho = DATA_DIR / c.arquivo
    if not c.arquivo or not caminho.exists():
        raise HTTPException(404, "Prancha não encontrada.")
    return Response(caminho.read_bytes(), media_type="application/pdf",
                    headers={"Content-Disposition": f"inline; filename=prancha_{c.id}.pdf"})


@app.get("/cadastro/{cid}/texto")
def cadastro_texto(request: Request, cid: int, db: Session = Depends(get_db)):
    """Diagnóstico do leitor: linhas de texto da prancha com a posição (y) e o x de cada palavra.
    Filtros: y0, y1, x0, x1 (pontos do PDF) e busca (só linhas que contêm o texto)."""
    import pymupdf
    from . import pranchas as pr
    c = db.get(CadastroPeca, cid) or _404()
    qp = request.query_params
    f = lambda k, d: float(qp.get(k) or d)
    y0, y1, x0, x1 = f("y0", -1), f("y1", 1e9), f("x0", -1), f("x1", 1e9)
    busca = pr._n(qp.get("busca", ""))
    with pymupdf.open(DATA_DIR / c.arquivo) as doc:
        pg = doc[0]
        if qp.get("modo") == "texto":
            toks, fonte = pr._palavras(pg), "texto (forçado)"
        else:
            toks, fonte = pr._tokens(pg)
        cab = f"{c.nome_arquivo} | página {pg.rect.width:.0f}x{pg.rect.height:.0f} rot {pg.rotation} | {len(toks)} palavras | leitura: {fonte}"
    saida = [cab]
    for l in pr._linhas(toks):
        l = [t for t in l if x0 <= t.xc <= x1]
        if not l or not (y0 <= l[0].yc <= y1):
            continue
        if busca and busca not in pr._n(pr._texto(l)):
            continue
        saida.append(f"{l[0].yc:6.0f} | " + "  ".join(f"{t.t}@{t.xc:.0f}" for t in l))
    return Response("\n".join(saida), media_type="text/plain; charset=utf-8")


@app.post("/cadastro/{cid}/excluir")
def cadastro_excluir(request: Request, cid: int, db: Session = Depends(get_db)):
    c = db.get(CadastroPeca, cid) or _404()
    oid = c.obra_id
    if c.arquivo:
        (DATA_DIR / c.arquivo).unlink(missing_ok=True)
    db.delete(c)
    db.commit()
    _flash(request, f"Cadastro de {c.peca} excluído.")
    return RedirectResponse(_pecas_url(db.get(Obra, oid)), status_code=303)


# ======================================================== RDF (relatório diário de fabricação)
def _rdf_nav(d: date, nave: str = "") -> dict:
    from . import rdf
    ant = d - timedelta(days=1)
    ant = ant - timedelta(days=1) if ant.weekday() == 6 else ant
    prox = d + timedelta(days=1)
    prox = prox + timedelta(days=1) if prox.weekday() == 6 else prox
    return {"d": d, "nave": nave, "ant": ant.isoformat(), "prox": prox.isoformat() if prox <= rdf.hoje_prod() else "",
            "hoje": rdf.hoje_prod().isoformat(), "NAVES": rdf.NAVES, "NOMES_AREA": rdf.NOMES_AREA, "CADEIA": rdf.CADEIA, "CURTO": rdf.CURTO}


def _rdf_email_para(db: Session) -> list[str]:
    try:
        return json.loads(_cfg(db, "rdf_email") or "{}").get("para", [])
    except ValueError:
        return []


@app.get("/rdf")
def rdf_inicio():
    return RedirectResponse("/rdf/producao", status_code=303)


@app.get("/rdf/producao", response_class=HTMLResponse)
def rdf_producao(request: Request, dia: str | None = None, nave: str = "", db: Session = Depends(get_db)):
    from . import rdf
    d = _data(dia) or rdf.ultimo_dia()
    if nave in ("N4", rdf.ARM):
        return RedirectResponse(f"/rdf/armacao?dia={d.isoformat()}", status_code=303)
    nave = nave if nave in rdf.NAVES else ""
    x = rdf.rdf_dia(db, d, nave) if nave else None
    ajuste = None
    if x and x.fechado_em and x.retrato:
        r = x.retrato
        vivo = rdf.producao(db, d, nave)
        a, b = (r.get("kpi") or {}).get("ppc"), vivo["kpi"]["ppc"]
        if a != b or r["kpi"].get("no_prazo") != vivo["kpi"]["no_prazo"]:
            ajuste = {"ppc": b, "no_prazo": vivo["kpi"]["no_prazo"], "prog": vivo["kpi"]["prog"]}
    else:
        r = rdf.producao(db, d, nave)
    fechadas = {y.area for y in db.scalars(select(RDFDia).where(RDFDia.dia == d, RDFDia.fechado_em.is_not(None)))}
    return tpl.TemplateResponse(request, "rdf_producao.html", {"r": r, "fech": x if x and x.fechado_em else None, "fechadas": fechadas,
                                                                "fech_em": rdf.f_dh(rdf.local(x.fechado_em)) if x and x.fechado_em else "",
                                                                "ajuste": ajuste, "aba": "producao", **_rdf_nav(d, nave)})


@app.get("/rdf/fechamento", response_class=HTMLResponse)
def rdf_fechamento(request: Request, dia: str | None = None, nave: str = "", db: Session = Depends(get_db)):
    from . import rdf
    if nave in ("N4", rdf.ARM):
        return RedirectResponse(f"/rdf/armacao?dia={dia or ''}", status_code=303)
    abertos = rdf.dias_abertos(db)
    d = _data(dia)
    if not d or nave not in rdf.NAVES:   # sem escolha: o primeiro dia aberto com causa faltando
        nav_ = [a for a in abertos if a["nave"] in rdf.NAVES]
        alvo = next((a for a in nav_ if not a["fechado"] and a["sem_causa"]), None) or next((a for a in nav_ if not a["fechado"]), None)
        if alvo:
            d, nave = date.fromisoformat(alvo["dia"]), alvo["nave"]
        else:
            d, nave = d or rdf.ultimo_dia(), nave if nave in rdf.NAVES else "N1"
    x = rdf.rdf_dia(db, d, nave)
    r = x.retrato if x and x.fechado_em and x.retrato else rdf.producao(db, d, nave)
    return tpl.TemplateResponse(request, "rdf_fechamento.html", {
        "r": r, "abertos": abertos, "fech": x if x and x.fechado_em else None, "rd": x,
        "fech_em": rdf.f_dh(rdf.local(x.fechado_em)) if x and x.fechado_em else "", "oc": (x.ocorrencias or {}) if x else {},
        "pend": rdf.pendencias_fechamento(r), "para": "; ".join(_rdf_email_para(db)), "aba": "fechamento",
        "andamento": d >= rdf.hoje_prod(), **_rdf_nav(d, nave)})


def _json_erro(e: Exception):
    return JSONResponse({"ok": False, "erro": str(e)[:400]}, status_code=400)


@app.post("/rdf/justificar")
def rdf_justificar(dados: dict = Body(...), db: Session = Depends(get_db)):
    from . import rdf
    try:
        itens = dados.get("itens") if isinstance(dados.get("itens"), list) else [dados]
        n = 0
        for it in itens:
            rdf.justificar(db, int(it.get("item_id") or 0), it)
            n += 1
    except (ValueError, TypeError) as e:
        db.rollback()
        return _json_erro(e)
    return {"ok": True, "n": n}


@app.post("/rdf/ocorrencias")
def rdf_ocorrencias(request: Request, dados: dict = Body(...), db: Session = Depends(get_db)):
    from . import rdf
    d = _data(dados.get("dia"))
    area = str(dados.get("area") or "")
    if not d or area not in rdf.NAVES + [rdf.ARM]:
        return _json_erro(ValueError("Dia ou área inválidos."))
    try:
        rdf.gravar_ocorrencias(db, d, area, dados, _quem(request))
    except ValueError as e:
        db.rollback()
        return _json_erro(e)
    return {"ok": True}


@app.post("/rdf/fechar")
def rdf_fechar(request: Request, dados: dict = Body(...), db: Session = Depends(get_db)):
    from . import rdf
    d = _data(dados.get("dia"))
    area = str(dados.get("area") or "")
    if not d or area not in rdf.NAVES + [rdf.ARM]:
        return _json_erro(ValueError("Dia ou área inválidos."))
    try:
        if area == rdf.ARM:
            rdf.fechar_armacao(db, d, _quem(request), bool(dados.get("enviar")) and bool(_rdf_email_para(db)))
        else:
            rdf.fechar(db, d, area, _quem(request), bool(dados.get("enviar")) and bool(_rdf_email_para(db)))
    except ValueError as e:
        db.rollback()
        return _json_erro(e)
    return {"ok": True}


@app.post("/rdf/reabrir")
def rdf_reabrir(request: Request, dados: dict = Body(...), db: Session = Depends(get_db)):
    from . import rdf
    d = _data(dados.get("dia"))
    area = str(dados.get("area") or "")
    if not d or area not in rdf.NAVES + [rdf.ARM]:
        return _json_erro(ValueError("Dia ou área inválidos."))
    rdf.reabrir(db, d, area, _quem(request))
    return {"ok": True}


@app.post("/rdf/email")
def rdf_email_config(dados: dict = Body(...), db: Session = Depends(get_db)):
    from . import semana as sm
    para = sm.enderecos(str(dados.get("para") or ""))
    _cfg_grava(db, "rdf_email", json.dumps({"para": para}, ensure_ascii=False))
    db.commit()
    return {"ok": True, "para": para}


@app.post("/rdf/reenviar")
def rdf_reenviar(dados: dict = Body(...), db: Session = Depends(get_db)):
    from . import rdf
    d = _data(dados.get("dia"))
    x = rdf.rdf_dia(db, d, str(dados.get("area") or "")) if d else None
    if not x or not x.fechado_em:
        return _json_erro(ValueError("Só dá para enviar um dia fechado."))
    if not _rdf_email_para(db):
        return _json_erro(ValueError("Cadastre os destinatários do e-mail."))
    x.envio = {"pedido": rdf.agora().isoformat(timespec="minutes")}
    db.commit()
    return {"ok": True}


@app.get("/rdf/armacao", response_class=HTMLResponse)
def rdf_armacao(request: Request, dia: str | None = None, db: Session = Depends(get_db)):
    from . import rdf
    d = _data(dia) or rdf.ultimo_dia()
    x = rdf.rdf_dia(db, d, rdf.ARM)
    a = x.retrato if x and x.fechado_em and x.retrato else rdf.armacao(db, d)
    return tpl.TemplateResponse(request, "rdf_armacao.html", {"a": a, "fech": x if x and x.fechado_em else None, "para": "; ".join(_rdf_email_para(db)),
                                                              "fech_em": rdf.f_dh(rdf.local(x.fechado_em)) if x and x.fechado_em else "",
                                                              "oc": (x.ocorrencias or {}) if x else {}, "aba": "armacao", **_rdf_nav(d)})


@app.get("/rdf/qualidade", response_class=HTMLResponse)
def rdf_qualidade(request: Request, dia: str | None = None, db: Session = Depends(get_db)):
    from . import rdf
    d = _data(dia) or rdf.ultimo_dia()
    return tpl.TemplateResponse(request, "rdf_qualidade.html", {"q": rdf.qualidade(db, d), "aba": "qualidade", **_rdf_nav(d)})


@app.get("/rdf/painel", response_class=HTMLResponse)
def rdf_painel(request: Request, semana: str | None = None, db: Session = Depends(get_db)):
    from . import rdf
    s = _data(semana) or rdf.ultimo_dia()
    seg = rdf.segunda(s)
    pn = rdf.painel(db, seg)
    return tpl.TemplateResponse(request, "rdf_painel.html", {"p": pn, "aba": "painel",
                                                             "prox_ok": date.fromisoformat(pn["prox"]) <= rdf.hoje_prod(), **_rdf_nav(seg)})


def _rdf_pdf(db: Session, d: date, nave: str) -> bytes:
    from . import rdf
    if nave == rdf.ARM:
        x = rdf.rdf_dia(db, d, rdf.ARM)
        a = x.retrato if x and x.fechado_em and x.retrato else rdf.armacao(db, d)
        html = tpl.env.get_template("rdf_pdf_arm.html").render(a=a, fech=x if x and x.fechado_em else None, oc=(x.ocorrencias or {}) if x else {},
                                                               fech_em=rdf.f_dh(rdf.local(x.fechado_em)) if x and x.fechado_em else "")
        return rdf.pdf(html)
    x = rdf.rdf_dia(db, d, nave) if nave else None
    r = x.retrato if x and x.fechado_em and x.retrato else rdf.producao(db, d, nave)
    html = tpl.env.get_template("rdf_pdf.html").render(r=r, fech=x if x and x.fechado_em else None, CADEIA=rdf.CADEIA, CURTO=rdf.CURTO,
                                                       fech_em=rdf.f_dh(rdf.local(x.fechado_em)) if x and x.fechado_em else "")
    return rdf.pdf(html)


@app.get("/rdf/pdf")
def rdf_pdf(dia: str | None = None, nave: str = "", db: Session = Depends(get_db)):
    from . import rdf
    d = _data(dia) or rdf.ultimo_dia()
    nave = rdf.ARM if nave in (rdf.ARM, "N4") else nave if nave in rdf.NAVES else ""
    nome = f"RDF_{'N4_armacao' if nave == rdf.ARM else nave or 'naves'}_{d:%d-%m-%Y}.pdf"
    return Response(_rdf_pdf(db, d, nave), media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{nome}"'})


# ======================================================== rascunhos e aprovação do planejamento
@app.get("/planejar/rascunhos", response_class=HTMLResponse)
def rascunhos_tela(request: Request, msg: str = "", erro: str = "", db: Session = Depends(get_db)):
    from . import rascunhos as rc
    hoje = pl.hoje_bahia()
    seg = rc.proxima_segunda(hoje)
    of = rc.oficial(db)
    fer = pl.feriados(db)
    return tpl.TemplateResponse(request, "rascunhos.html", {
        "lista": [rc.resumo_lista(db, r) for r in rc.lista(db)], "oficial": of, "aprovacoes": rc.aprovacoes(db),
        "seg": seg, "sab": seg + timedelta(days=5), "fim15": seg + timedelta(days=12), "hoje": hoje,
        "feriados": sorted((d, m) for d, m in fer.items() if d >= hoje - timedelta(days=7)),
        "msg": msg[:300], "erro": erro[:300], "pode": request.state.nivel_pagina >= 2, "base": ultima_base(db)})


def _volta(url: str, msg: str = "", erro: str = ""):
    sep = "&" if "?" in url else "?"
    return RedirectResponse(url + (f"{sep}msg={quote(msg)}" if msg else "") + (f"{sep}erro={quote(erro)}" if erro else ""), status_code=303)


@app.post("/planejar/rascunhos/gerar")
def rascunhos_gerar(request: Request, de: str = Form(...), ate: str = Form(...), db: Session = Depends(get_db)):
    from . import rascunhos as rc
    d0, d1 = _data(de), _data(ate)
    if not d0 or not d1 or d1 < d0 or (d1 - d0).days > 45:
        return _volta("/planejar/rascunhos", erro="Período inválido (até 45 dias).")
    try:
        r = rc.gerar(db, d0, d1, _quem(request))
    except ValueError as e:
        db.rollback()
        return _volta("/planejar/rascunhos", erro=str(e))
    return RedirectResponse(f"/planejar/rascunhos/{r.id}", status_code=303)


@app.post("/planejar/rascunhos/copiar")
def rascunhos_copiar(request: Request, de: str = Form(""), ate: str = Form(""), db: Session = Depends(get_db)):
    from . import rascunhos as rc
    try:
        r = rc.copiar_oficial(db, _quem(request), _data(de), _data(ate))
    except ValueError as e:
        return _volta("/planejar/rascunhos", erro=str(e))
    d0 = _data(de) or rc.proxima_segunda(pl.hoje_bahia())
    d1 = _data(ate) or d0 + timedelta(days=13)
    if "application/json" in request.headers.get("accept", ""):
        return {"ok": True, "url": f"/planejar?rev={r.id}&de={d0.isoformat()}&ate={d1.isoformat()}"}
    return RedirectResponse(f"/planejar?rev={r.id}&de={d0.isoformat()}&ate={d1.isoformat()}", status_code=303)


@app.post("/planejar/rascunhos/{rid}/duplicar")
def rascunhos_duplicar(request: Request, rid: int, db: Session = Depends(get_db)):
    from . import rascunhos as rc
    r = db.get(RevisaoProg, rid) or _404()
    n = rc.duplicar(db, r, _quem(request))
    return RedirectResponse(f"/planejar/rascunhos/{n.id}", status_code=303)


@app.post("/planejar/rascunhos/{rid}/excluir")
def rascunhos_excluir(rid: int, db: Session = Depends(get_db)):
    r = db.get(RevisaoProg, rid) or _404()
    if not r.rascunho:
        return _volta("/planejar/rascunhos", erro="Só rascunho pode ser excluído aqui.")
    nome = r.nome
    db.delete(r)
    db.commit()
    return _volta("/planejar/rascunhos", msg=f"Rascunho excluído: {nome}")


@app.get("/planejar/rascunhos/{rid}", response_class=HTMLResponse)
def rascunho_tela(request: Request, rid: int, de: str = "", ate: str = "", msg: str = "", erro: str = "", db: Session = Depends(get_db)):
    from . import rascunhos as rc
    r = db.get(RevisaoProg, rid) or _404()
    if not r.rascunho:
        return RedirectResponse(f"/planejar?rev={rid}", status_code=303)
    p0, p1 = rc.periodo(r)
    hoje = pl.hoje_bahia()
    d0 = _data(de) or max(p0, hoje)
    d1 = _data(ate) or max(p1, d0)
    cmp = rc.comparar(db, r, d0, d1)
    dias = pl.dias_periodo(d0, d1)
    return tpl.TemplateResponse(request, "rascunho.html", {
        "r": r, "rel": r.relatorio or {}, "ra": (r.relatorio or {}).get("rascunho") or {}, "de": d0, "ate": d1, "p0": p0, "p1": p1,
        "cmp": cmp, "dias": dias, "hoje": hoje, "feriados": pl.feriados(db),
        "sab_ok": pl.sabados_trabalhados(db), "msg": msg[:300], "erro": erro[:300], "pode": request.state.nivel_pagina >= 2,
        "DIAS": ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"], "base": ultima_base(db)})


@app.post("/planejar/rascunhos/{rid}/aprovar")
def rascunho_aprovar(request: Request, rid: int, de: str = Form(...), ate: str = Form(...), db: Session = Depends(get_db)):
    from . import rascunhos as rc
    r = db.get(RevisaoProg, rid) or _404()
    d0, d1 = _data(de), _data(ate)
    if not d0 or not d1:
        return _volta(f"/planejar/rascunhos/{rid}", erro="Informe o período.")
    try:
        nova = rc.aprovar(db, r, d0, d1, _quem(request))
    except ValueError as e:
        db.rollback()
        return _volta(f"/planejar/rascunhos/{rid}?de={de}&ate={ate}", erro=str(e))
    a = nova.relatorio["aprovacao"]
    return _volta(f"/planejar?de={d0.isoformat()}&ate={d1.isoformat()}",
                  msg=f"Aprovado: {d0:%d/%m} a {d1:%d/%m} agora é o plano oficial ({a['pecas']} peças; {a['entram']} entraram, {a['saem']} saíram, {a['mudam']} mudaram).")


@app.post("/planejar/feriados")
def planejar_feriados(dia: str = Form(...), motivo: str = Form(""), acao: str = Form("incluir"), volta: str = Form("/planejar/rascunhos"),
                      db: Session = Depends(get_db)):
    d = _data(dia)
    if not d:
        return _volta("/planejar/rascunhos", erro="Data inválida.")
    fs = pl.feriados(db)
    if acao == "tirar":
        fs.pop(d, None)
    else:
        fs[d] = motivo.strip() or "Feriado"
    pl.gravar_feriados(db, fs)
    destino = volta if volta.startswith("/planejar") else "/planejar/rascunhos"
    return _volta(destino, msg=(f"{d:%d/%m} sem produção ({fs[d]})." if acao != "tirar" else f"{d:%d/%m} voltou a ter produção."))


@app.get("/rdf/semana", response_class=HTMLResponse)
def rdf_semana(request: Request, semana: str | None = None, db: Session = Depends(get_db)):
    from . import rdf
    seg = rdf.segunda(_data(semana) or rdf.ultimo_dia())
    s = rdf.resumo_semana(db, seg)
    return tpl.TemplateResponse(request, "rdf_semana.html", {"s": s, "aba": "semana",
                                                             "prox_ok": date.fromisoformat(s["prox"]) <= rdf.hoje_prod(), **_rdf_nav(seg)})


@app.get("/rdf/semana/pdf")
def rdf_semana_pdf(semana: str | None = None, db: Session = Depends(get_db)):
    from . import rdf
    seg = rdf.segunda(_data(semana) or rdf.ultimo_dia())
    s = rdf.resumo_semana(db, seg)
    html = tpl.env.get_template("rdf_semana_pdf.html").render(s=s, NOMES_AREA=rdf.NOMES_AREA, NAVES=rdf.NAVES)
    return Response(rdf.pdf(html), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="RDF_resumo_semana_{seg:%d-%m-%Y}.pdf"'})
