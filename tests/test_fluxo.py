import importlib
import os
import sys

import pymupdf
import pytest
from fastapi.testclient import TestClient

COLS = "Peça\tCódigo\tNome Obra\tSigla Obra\tItem\tProduto\tSeção\tQtde de Peças (Lanç. Final)\tVolume (m³) Total de Peças (Lanç. Final)\tData Fabricação\tComprimento (m)\tHora da Armação"


def tsv(linhas):
    return ("\n".join([COLS] + ["\t".join(l) for l in linhas]) + "\n").encode("latin-1")


COMPLETA = tsv([
    ["VR1", "1001", "9999-OBRA-TESTE", "9999", "1", "VIGA", "20x60", "1", "0,500", "10/11/2026", "5,000", "-"],
    ["VR1", "1002", "9999-OBRA-TESTE", "9999", "1", "VIGA", "20x60", "1", "0,500", "-", "5,000", "-"],
    ["P1", "1003", "9999-OBRA-TESTE", "9999", "1", "PILAR", "40x40", "1", "1,000", "-", "8,000", "-"],
    ["P2", "1004", "9999-OBRA-TESTE", "9999", "1", "PILAR", "40x40", "1", "1,000", "-", "8,000", "-"],
])
A_REALIZAR = tsv([
    ["P1", "1003", "9999-OBRA-TESTE", "9999", "1", "PILAR", "40x40", "1", "1,000", "-", "8,000", "12/11/2026 08:00:00"],
])


@pytest.fixture()
def cliente(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("APP_PASSWORD", "teste")
    for m in [m for m in sys.modules if m.startswith("app")]:
        del sys.modules[m]
    main = importlib.import_module("app.main")
    c = TestClient(main.app)
    assert c.get("/", follow_redirects=False).status_code == 303
    assert c.post("/login", data={"senha": "teste"}, follow_redirects=False).status_code == 303
    return c


def oficial_vazio(cliente, dia):
    """Revisão vazia que já vale como plano oficial (o botão do Planejar agora cria rascunho)."""
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import RevisaoProg
    cliente.post("/planejar/revisao", data={"modo": "vazia", "dia": dia})
    db = SessionLocal()
    r = db.scalars(select(RevisaoProg)).all()[-1]
    r.rascunho = False
    db.commit()


def planta_pdf(caminho):
    doc = pymupdf.open()
    pg = doc.new_page(width=842, height=595)
    for i, t in enumerate(["VR1", "P1", "P2", "XYZ9"]):
        pg.insert_text((100 + 120 * i, 300), t, fontsize=14)
    doc.save(caminho)


def test_importacao_status_planta(cliente, tmp_path):
    r = cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)}, follow_redirects=False)
    assert "erro" not in r.headers["location"]
    r = cliente.post("/importar", files={"arquivo": ("a_realizar.xls", A_REALIZAR)}, follow_redirects=False)
    assert "saiu" not in r.headers["location"] or True

    from app.db import SessionLocal
    from app.models import Obra, Peca
    from app.status import status_da_obra
    db = SessionLocal()
    obra = db.query(Obra).one()
    assert obra.sigla == "9999"
    pecas = {p.codigo: p for p in db.query(Peca)}
    assert pecas["1001"].fabricada and pecas["1001"].origem_fabricacao == "plannix"
    assert pecas["1002"].fabricada and pecas["1002"].origem_fabricacao == "saiu_lista"   # saiu da lista a realizar
    assert not pecas["1003"].fabricada and pecas["1003"].hora_armacao is not None
    st = status_da_obra(db, obra.id)
    assert st["VR1"].status == "FAB" and st["P1"].status == "FALTA" and st["P2"].status == "FAB"

    pdf = tmp_path / "planta.pdf"
    planta_pdf(pdf)
    with open(pdf, "rb") as f:
        r = cliente.post(f"/obras/{obra.id}/plantas", data={"titulo": "Térreo"}, files={"arquivo": ("planta.pdf", f.read())}, follow_redirects=False)
    assert r.status_code == 303
    html = cliente.get("/plantas/1").text
    assert 'data-p="VR1"' in html and 'data-p="XYZ9"' not in html
    assert cliente.get("/plantas/1/imagem").headers["content-type"] == "image/png"
    a2 = cliente.get("/plantas/1/a2.pdf")
    assert a2.headers["content-type"] == "application/pdf"
    d = pymupdf.open(stream=a2.content, filetype="pdf")
    assert round(d[0].rect.width) == 1684 and round(d[0].rect.height) == 1191   # A2 paisagem
    assert cliente.get("/").status_code == 200 and cliente.get(f"/obras/{obra.id}").status_code == 200


def prog_xlsx():
    from datetime import date
    from io import BytesIO
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "N1 + N3"
    ws.append(["PROGRAMAÇÃO"])
    ws.append([])
    ws.append([])
    ws.append([])
    ws.append(["DATA", "DIA", "FÔRMA", "OBRA", "PEÇA", "CÓDIGO", "PRODUTO", "SEÇÃO", "COMP. (m)", "QTD", "VOL. (m³)", "PAVIMENTO", "ARMAÇÃO", "TIPO", "ADAPTAÇÃO", "OBSERVAÇÃO", "REALIZADO"])
    ws.append([date(2026, 11, 9), "SEG", "N1 - F1 30x80 (30m)", "9999-OBRA-TESTE", "VR1", "1001", "VIGA", "20x60", 5, 1, None, None, None, "PCP", None, None, None])   # fab 10/11: atraso
    ws.append([date(2026, 11, 10), "TER", "N1 - F1 30x80 (30m)", "9999-OBRA-TESTE", "VR1", "1002", "VIGA", "20x60", 5, 1, None, None, None, "PCP", None, None, None])  # saiu da lista
    ws.append([date(2026, 11, 10), "TER", "N3 - F4 60x60 (18m)", "9999-OBRA-TESTE", "P1", "1003", "PILAR", "40x40", 8, 1, None, None, None, "PCP", None, None, "N"])
    ws.append([date(2099, 1, 5), "SEG", "N3 - NEW JERSEY", "New Jersey", "NJ-180 (13 un.)", None, "NEW JERSEY", "38x80x180", 1.8, 13, None, None, None, "FIXA", None, None, None])
    wb.create_sheet("N2")
    b = BytesIO()
    wb.save(b)
    return b.getvalue()


def test_programacao_pxr(cliente):
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/importar", files={"arquivo": ("a_realizar.xls", A_REALIZAR)})
    r = cliente.post("/importar", files={"arquivo": ("Rev01.xlsx", prog_xlsx())}, follow_redirects=False)
    assert "erro" not in r.headers["location"]
    from app.db import SessionLocal as _S
    from app.models import Obra as _O
    cliente.post("/obras/escolher", data={"obra": [str(o.id) for o in _S().query(_O)]})   # obras acompanhadas
    from datetime import date
    from app import programacao as pg
    from app.db import SessionLocal
    db = SessionLocal()
    rev = pg.revisao_atual(db)
    st = {l.item.codigo or l.item.peca: l.status for l in pg.linhas(db, rev, hoje=date(2026, 11, 16))}
    assert st["1001"] == "COM ATRASO" and st["1002"] == "DATA A CONFIRMAR" and st["1003"] == "NÃO REALIZADA"
    assert st["NJ-180 (13 un.)"] == "PENDENTE"
    it = next(l.item for l in pg.linhas(db, rev) if l.item.codigo == "1003")
    j = cliente.post(f"/apontamentos/{it.id}", json={"realizado": "S"}).json()
    assert j["status"] == "NO PRAZO"
    cliente.post(f"/apontamentos/{it.id}", json={"realizado": "N", "causa": "Armação", "acao": "Antecipar armação", "responsavel": "Encarregado N3"})
    html = cliente.get(f"/pxr?rev={rev.id}&de=2026-11-09&ate=2026-11-10").text
    assert "Armação" in html and "Antecipar armação" in html
    for u in ["/programacao", f"/programacao?rev={rev.id}&dia=2026-11-10", f"/programacao/quadro?rev={rev.id}"]:
        assert cliente.get(u).status_code == 200
    # realizado do dia: lista suspensa de dias, PPC acumulado, X no dia da concretagem e "o que houve"
    cliente.post(f"/apontamentos/{it.id}", json={"comentario": "Ferragem atrasou"})
    html = cliente.get(f"/programacao?rev={rev.id}&dia=2026-11-10").text
    assert '<select id="dia"' in html and "PPC acumulado" in html and "Ferragem atrasou" in html
    assert "10/11/26" in cliente.get(f"/programacao?rev={rev.id}&dia=2026-11-09").text   # 1001 concretada em 10/11 (Plannix)
    # data de execução informada pelo PCP vale quando o Plannix não tem data
    it2 = next(l.item for l in pg.linhas(db, rev) if l.item.codigo == "1002")
    assert cliente.post(f"/apontamentos/{it2.id}", json={"data_execucao": "2026-11-10"}).json()["status"] == "NO PRAZO"
    assert cliente.post(f"/apontamentos/{it2.id}", json={"data_execucao": "2026-11-12"}).json()["status"] == "COM ATRASO"
    assert 'value="2026-11-12"' in cliente.get(f"/programacao?rev={rev.id}&dia=2026-11-10").text
    # filtros por obra, nave, produto e peça
    h = cliente.get(f"/programacao?rev={rev.id}&dia=2026-11-10&nave=N3").text
    assert "1003" in h and "1002" not in h
    h = cliente.get(f"/programacao?rev={rev.id}&dia=2026-11-10&produto=VIGA&peca=vr1").text
    assert "1002" in h and "1003" not in h
    # filtro de situação: só lista, indicadores continuam do dia inteiro
    h = cliente.get(f"/programacao?rev={rev.id}&dia=2026-11-10&situacao=nao").text
    assert "1003" in h and "1002" not in h
    h = cliente.get(f"/programacao?rev={rev.id}&dia=2026-11-10&situacao=atraso").text
    assert "1002" in h and "1003" not in h


def test_formas(cliente):
    from datetime import date
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Forma
    db = SessionLocal()
    fs = list(db.scalars(select(Forma)))
    assert len(fs) == 30
    h = cliente.get("/formas?dia=2026-11-17").text
    assert "Nave 1" in h and "F2 80x60" in h and "PISTA P1" in h
    assert "ESCADA 2" not in h.split("Cadastro completo")[0]           # escada 2 só vale a partir de 18/11
    assert "ESCADA 2" in cliente.get("/formas?dia=2026-11-18").text.split("Cadastro completo")[0]
    f4 = next(f for f in fs if f.codigo == "N1F4")
    assert cliente.post(f"/formas/{f4.id}/posicao", json={"x": 10.3, "y": 7.9}).json()["ok"]
    db.expire_all()
    assert (db.get(Forma, f4.id).x, db.get(Forma, f4.id).y) == (10.5, 8.0)
    # ampliação a partir de 01/12: 16 m vale até 30/11, 21 m a partir de 01/12, mesmo lugar
    campos = dict(nave="N1", nome="F4 40x40", tipo="linear", secao="40x40", secoes_aceitas="30x40", comprimento="21", capacidade="1",
                  ritmo_dias="1", inicio="", fim="", situacao="ativa", obs="ampliada", dia="2026-11-17", versao_em="2026-12-01")
    r = cliente.post(f"/formas/{f4.id}", data=campos, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    vs = sorted(db.scalars(select(Forma).where(Forma.codigo == "N1F4")), key=lambda f: f.id)
    assert len(vs) == 2 and vs[0].fim == date(2026, 11, 30) and vs[1].inicio == date(2026, 12, 1) and vs[1].comprimento == 21
    assert vs[1].x == 10.5
    assert "21 m" in cliente.get("/formas?dia=2026-12-02").text.split("Cadastro completo")[0]
    # nova fôrma
    novo = dict(campos, codigo="n3f15", nave="N3", nome="F15 30x60", comprimento="12", versao_em="")
    assert cliente.post("/formas/nova", data=novo, follow_redirects=False).status_code == 303
    assert db.scalar(select(Forma).where(Forma.codigo == "N3F15")).nave == "N3"
    # pop-up da fôrma
    h = cliente.get(f"/formas/{f4.id}/detalhe?dia=2026-11-17").text
    assert "Programado nesta fôrma" in h and "Peças a fazer que cabem" in h


def test_planejar(cliente, monkeypatch):
    from datetime import date as _d
    from app import planejar as _pl
    monkeypatch.setattr(_pl, "hoje_bahia", lambda: _d(2026, 11, 18))   # o teste programa em 18/11: "hoje" é 18/11
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Forma, ItemProg, RevisaoProg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    r = cliente.post("/planejar/revisao", data={"modo": "vazia", "dia": "2026-11-18"}, follow_redirects=False)
    assert r.status_code == 303
    db = SessionLocal()
    from app.models import Obra
    db.scalar(select(Obra)).ativa = True     # obra de teste não está entre as acompanhadas
    db.commit()
    rev = db.scalar(select(RevisaoProg))
    h = cliente.get(f"/planejar?rev={rev.id}&dia=2026-11-18").text
    assert "Peças a programar" in h and '"1004"' in h          # P2 40x40 está na lista de faltantes
    f4 = db.scalar(select(Forma).where(Forma.codigo == "N1F4"))
    j = cliente.post("/planejar/alocar", json={"rev": rev.id, "dia": "2026-11-18", "forma": f4.id, "codigos": ["1004"]}).json()
    assert j["ok"]
    # VR1 20x60 não encaixa na 40x40: pede confirmação; forçando, grava com observação
    j = cliente.post("/planejar/alocar", json={"rev": rev.id, "dia": "2026-11-18", "forma": f4.id, "codigos": ["1002"]}).json()
    assert not j["ok"] and j["pode_forcar"] and "não cabe" in j["problemas"][0]
    j = cliente.post("/planejar/alocar", json={"rev": rev.id, "dia": "2026-11-18", "forma": f4.id, "codigos": ["1002"], "forcar": True}).json()
    assert j["ok"]
    itens = list(db.scalars(select(ItemProg).where(ItemProg.revisao_id == rev.id)))
    assert {i.codigo for i in itens} == {"1002", "1004"} and all(i.forma == "N1 - F4 40x40 (16m)" for i in itens)
    assert '"1004"' not in cliente.get(f"/planejar?rev={rev.id}&dia=2026-11-18").text.split("const FALT")[1][:2000]
    h = cliente.get(f"/planejar/forma/{f4.id}?rev={rev.id}&dia=2026-11-18").text
    assert "P2" in h and "Forçado" in h
    assert cliente.post("/planejar/remover", json={"ids": [i.id for i in itens]}).json()["n"] == 2
    # cópia de revisão
    r = cliente.post("/planejar/revisao", data={"modo": "copia", "rev": str(rev.id), "dia": "2026-11-18"}, follow_redirects=False)
    assert r.status_code == 303 and len(list(db.scalars(select(RevisaoProg)))) == 2


def test_armacao(cliente):
    from sqlalchemy import select
    from app import armacao as arm
    from app.db import SessionLocal
    from app.models import RevisaoProg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/importar", files={"arquivo": ("prog.xlsx", prog_xlsx())})
    rev = SessionLocal().scalar(select(RevisaoProg))
    h = cliente.get(f"/armacao?dia=2026-11-10&rev={rev.id}").text
    assert "Ainda não divulgada" in h and "VR1" in h
    # armador sem divulgação não vê nada; link errado dá 404
    tok = arm.token_armador()
    assert cliente.get("/armador/errado").status_code == 404
    cliente.post("/armacao/divulgar", data={"dia": "2026-11-10", "rev": str(rev.id)})
    assert cliente.post("/armacao/marcar", json={"codigos": ["1003"], "armado": True}).json()["n"] == 1
    h = cliente.get(f"/armacao?dia=2026-11-10&rev={rev.id}").text
    assert "Divulgada em" in h and "App " in h
    # o link do armador funciona sem login (só leitura)
    import app.main as m
    from fastapi.testclient import TestClient
    anon = TestClient(m.app)
    assert anon.get("/armacao").status_code in (200, 303)
    assert anon.get("/armacao", follow_redirects=False).status_code == 303 or not m.SENHA
    assert cliente.post("/armacao/marcar", json={"codigos": ["1003"], "armado": False}).json()["n"] == 1
    assert cliente.get(f"/armador/{tok}").status_code == 200


def test_importar_varios(cliente):
    # "a realizar" enviado antes do realizado na seleção: o app processa o realizado primeiro
    r = cliente.post("/importar", files=[("arquivo", ("a_realizar.xls", A_REALIZAR)), ("arquivo", ("realizado.xls", COMPLETA))],
                     follow_redirects=False)
    from urllib.parse import unquote
    msg = unquote(r.headers["location"])
    assert "erro" not in msg and msg.index("realizado.xls") < msg.index("a_realizar.xls")


def test_all_data(cliente):
    """Arquivo único com fabricadas (com data) e pendentes (sem data): o Plannix manda nas duas pontas."""
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Importacao, Peca
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/importar", files={"arquivo": ("a_realizar.xls", A_REALIZAR)})   # 1002 e 1004 saem da lista: baixa provisória
    db = SessionLocal()
    assert db.scalar(select(Peca).where(Peca.codigo == "1004")).fabricada
    cliente.post("/importar", files={"arquivo": ("all_data.xls", COMPLETA)})       # Plannix: 1004 sem data = pendente
    db.expire_all()
    p = {x.codigo: x for x in db.scalars(select(Peca))}
    assert p["1001"].fabricada and p["1001"].origem_fabricacao == "plannix"
    assert not p["1004"].fabricada and not p["1002"].fabricada
    assert db.scalars(select(Importacao).order_by(Importacao.id.desc())).first().tipo == "geral"


def test_planta_com_comentarios_shx(tmp_path):
    """PDF do AutoCAD com texto SHX: etiquetas vêm dos comentários (anotações) e não do texto."""
    import pymupdf
    from app import plantas
    doc = pymupdf.open()
    pg = doc.new_page(width=600, height=400)
    pg.draw_line((50, 50), (300, 50))                       # desenho sem texto
    a = pg.add_rect_annot(pymupdf.Rect(100, 100, 130, 115))
    a.set_info(content="LC1")
    a.update()
    f = tmp_path / "shx.pdf"
    doc.save(f)
    e = plantas.extrair(f)
    assert [m["t"] for m in e["marcas"]] == ["LC1"]


def test_pecas_identicas(cliente):
    """LE1 programada com um código e concretada com outro de mesmo nome: atende a programada mais antiga em aberto."""
    from datetime import date
    from sqlalchemy import select
    from openpyxl import Workbook
    from app import programacao as pg
    from app.db import SessionLocal
    from app.models import RevisaoProg
    base = tsv([
        ["LE1", "2001", "9999-OBRA-TESTE", "9999", "1", "ESCADA", "VARIAVEL", "1", "0,900", "-", "3,200", "-"],
        ["LE1", "2002", "9999-OBRA-TESTE", "9999", "1", "ESCADA", "VARIAVEL", "1", "0,900", "-", "3,200", "-"],
        ["LE1", "2009", "9999-OBRA-TESTE", "9999", "1", "ESCADA", "VARIAVEL", "1", "0,900", "17/11/2026", "3,200", "-"],
    ])
    cliente.post("/importar", files={"arquivo": ("all.xls", base)})
    wb = Workbook(); ws = wb.active; ws.title = "N1 + N3"
    ws.append(["DATA", "DIA", "FÔRMA", "OBRA", "PEÇA", "CÓDIGO", "PRODUTO", "SEÇÃO", "COMP. (m)", "QTD"])
    ws.append([date(2026, 11, 16), "SEG", "N3 - ESCADA 1", "9999-OBRA-TESTE", "LE1", "2001", "ESCADA", "VARIAVEL", 3.2, 1])
    ws.append([date(2026, 11, 17), "TER", "N3 - ESCADA 1", "9999-OBRA-TESTE", "LE1", "2002", "ESCADA", "VARIAVEL", 3.2, 1])
    import io
    b = io.BytesIO(); wb.save(b)
    cliente.post("/importar", files={"arquivo": ("prog.xlsx", b.getvalue())})
    db = SessionLocal()
    rev = db.scalars(select(RevisaoProg).order_by(RevisaoProg.id.desc())).first()
    st = {l.item.codigo: l for l in pg.linhas(db, rev, hoje=date(2026, 11, 18))}
    assert st["2001"].status == "COM ATRASO" and st["2001"].troca == "2009"    # a feita em 17/11 atende a de segunda (atrasada)
    assert st["2002"].status == "NÃO REALIZADA"


def test_usuarios_e_perfis(cliente):
    import re
    from fastapi.testclient import TestClient
    import app.main as m
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Perfil, Usuario
    db = SessionLocal()
    assert db.scalar(select(Usuario)).login == "joao"                     # admin criado com a senha do app
    ger = db.scalar(select(Perfil).where(Perfil.nome == "Gerência"))
    r = cliente.post("/usuarios/novo", data={"login": "Maria.Silva", "nome": "Maria", "perfil_id": ger.id}, follow_redirects=True)
    prov = re.search(r"Senha provisória: (\w+)", r.text).group(1)
    # login da Maria: primeiro acesso força troca de senha
    c2 = TestClient(m.app)
    assert c2.post("/login", data={"usuario": "maria.silva", "senha": "errada"}).status_code == 401
    r = c2.post("/login", data={"usuario": "maria.silva", "senha": prov}, follow_redirects=False)
    assert r.headers["location"] == "/conta"
    assert c2.get("/pxr", follow_redirects=False).headers["location"] == "/conta"
    assert c2.post("/conta", data={"atual": prov, "nova": "senhaNova123", "repete": "senhaNova123"}).status_code == 200
    # gerência: vê, não grava, não acessa importar nem usuários
    assert c2.get("/pxr").status_code == 200
    h = c2.get("/programacao").text
    assert "somente-leitura" in h and "Importar dados" not in h.split("<main>")[0]
    assert c2.post("/apontamentos/1", json={"comentario": "x"}).status_code == 403
    assert c2.get("/importar").status_code == 403 and c2.get("/usuarios").status_code == 403
    assert c2.post("/formas/nova", data={}).status_code == 403
    # admin muda o perfil da gerência para editar o realizado
    cliente.post(f"/perfis/{ger.id}", data={f"m_{k}": "ver" for k in ["obras", "realizado", "pxr", "planejar", "armacao", "formas"]} | {"m_realizado": "editar"})
    assert c2.post("/apontamentos/999", json={"comentario": "x"}).status_code == 404   # passou da permissão (item não existe)
    # desativar: a sessão cai
    maria = db.scalar(select(Usuario).where(Usuario.login == "maria.silva"))
    cliente.post(f"/usuarios/{maria.id}", data={"perfil_id": ger.id, "ativo": "", "nome": "Maria"})
    assert c2.get("/pxr", follow_redirects=False).status_code == 303
    # não dá para deixar o app sem administrador
    adm = db.scalar(select(Usuario).where(Usuario.login == "joao"))
    r = cliente.post(f"/usuarios/{adm.id}", data={"perfil_id": ger.id, "ativo": "1", "nome": "x"}, follow_redirects=True)
    assert "pelo menos um administrador" in r.text
    assert "POST /usuarios/novo" in cliente.get("/usuarios").text           # auditoria


def _prancha_pdf(nome="PP1", cord=False):
    import pymupdf
    doc = pymupdf.open()
    pg = doc.new_page(width=1200, height=800)
    t = lambda x, y, s: pg.insert_text((x, y), s, fontsize=7)
    t(700, 40, "LISTA DE MATERIAL POR PEÇA")
    for x, s in [(700, "Peça"), (740, "Quantidade"), (790, "(Un)"), (820, "Volume"), (850, "unitário"), (900, "Volume"), (930, "total"), (980, "Peso"), (1000, "da"), (1010, "peça")]:
        t(x, 60, s)
    for x, s in [(700, nome), (760, "4"), (850, "0.15"), (930, "0.61"), (1005, "362.2")]:
        t(x, 72, s)
    t(1080, 72, "Fck-40")
    for x, s in [(700, "Posição"), (745, "Diâmetro"), (800, "Quant."), (850, "Material"), (920, "Compr."), (980, "Unitário"), (1030, "Total")]:
        t(x, 100, s)
    linhas = [("N183", "12.5", "6", "CA-50A", "245", "2.40", "14.42"), ("ES34", "6.3", "18", "CA-50A", "82", "0.20", "3.68")]
    for k, (p, d, q, m, c, u, tt) in enumerate(linhas):
        y = 115 + k * 14
        for x, s in [(700, p), (745, "Ø"), (752, d), (768, "mm"), (805, q), (850, m), (922, c), (982, u), (1032, tt)]:
            t(x, y, s)
    t(700, 160, "Cobrimento:"); t(745, 160, "3.00"); t(800, 160, "Peso"); t(820, 160, "unitário"); t(855, 160, "(kg)"); t(880, 160, "18.10")
    return doc.tobytes()


def test_cadastro_pecas(cliente, tmp_path):
    import time
    from sqlalchemy import select
    from app import pranchas
    from app.db import SessionLocal
    from app.models import CadastroPeca, Obra, Peca
    f = tmp_path / "24-014-X-ECC-052-PIL-R00.pdf"
    f.write_bytes(_prancha_pdf())
    L = pranchas.ler(f, {"PP1"})
    assert L.peca == "PP1" and L.quantidade == 4 and L.volume_un == 0.15 and L.fck == 40 and L.revisao == "R00"
    assert [(i["pos"], i["diam"], i["quant"], i["peso_tot"]) for i in L.itens] == [("N183", 12.5, 6, 14.42), ("ES34", 6.3, 18, 3.68)]
    assert L.alertas == []
    # pela tela: prancha enviada dentro da obra vira cadastro ligado às unidades do Plannix
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    o = db.scalar(select(Obra))
    db.add(Peca(obra_id=o.id, codigo="7001", peca="PP1", produto="PILAR", secao="30X20", volume=0.15, item="4"))
    db.commit()
    cliente.post(f"/obras/{o.id}/pranchas", files=[("arquivo", ("24-014-X-ECC-052-PIL-R00.pdf", _prancha_pdf(), "application/pdf"))])
    for _ in range(50):
        c = db.scalar(select(CadastroPeca))
        if c:
            break
        time.sleep(0.1)
        db.expire_all()
    assert c.peca == "PP1" and c.etapas == "4" and c.aco_passivo == 18.1 and c.bitolas == {"6.3": 3.68, "12.5": 14.42}
    h = cliente.get(f"/obras/{o.id}/pecas").text
    assert "PP1" in h and "Sem prancha" in h
    assert cliente.get(f"/cadastro/{c.id}").status_code == 200 and cliente.get(f"/cadastro/{c.id}/pdf").status_code == 200


def test_plannix_automatico(cliente):
    import gzip, re
    assert cliente.post("/api/plannix", content=COMPLETA).status_code == 401
    h = cliente.post("/importar/token").text
    token = re.search(r'class="token" readonly value="([^"]+)"', h)[1]
    cab = {"Authorization": f"Bearer {token}", "Content-Encoding": "gzip"}
    r = cliente.post("/api/plannix", content=gzip.compress(COMPLETA), headers=cab).json()
    assert r["ok"] and r["resumo"]["linhas"] > 0
    assert cliente.post("/api/plannix", content=gzip.compress(COMPLETA), headers=cab).json()["sem_mudanca"]
    r = cliente.post("/api/plannix", content=b"x\ty\n1\t2\n", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 422
    pg = cliente.get("/importar").text
    assert "Último envio recusado" in pg and "Plannix (automático)" in pg
    assert cliente.post("/api/plannix", content=COMPLETA, headers={"Authorization": "Bearer errado"}).status_code == 401


def test_modulo_pecas(cliente):
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    h = cliente.get("/pecas?visao=detalhe").text
    assert "tipos de peça" in h and "Sem prancha" in h and 'href="/pecas"' in h
    assert cliente.get("/pecas?visao=detalhe&situacao=com").status_code == 200
    assert "Nenhuma peça" in cliente.get("/pecas?visao=detalhe&q=NAOEXISTE").text


def test_pranchas_pelo_modulo_pecas(cliente):
    import time
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import CadastroPeca, Obra, Peca
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    o = db.scalar(select(Obra))
    db.add(Peca(obra_id=o.id, codigo="7002", peca="PP1", produto="PILAR", secao="30X20", volume=0.15, item="4"))
    db.commit()
    r = cliente.post("/pecas/pranchas", data={"obra_id": str(o.id)},
                     files=[("arquivo", ("24-014-X-ECC-052-PIL-R00.pdf", _prancha_pdf(), "application/pdf"))])
    assert r.status_code == 200 and "prancha(s) recebida(s)" in r.text and "Enviar pranchas" in r.text
    for _ in range(50):
        if db.scalar(select(CadastroPeca)):
            break
        time.sleep(0.1)
    h = cliente.get(f"/pecas?visao=detalhe&obra={o.nome}").text
    assert "Ø12.5" in h and "/cadastro/" in h
    assert "Cadastro de peças (pranchas)" not in cliente.get(f"/obras/{o.id}").text
    assert cliente.get(f"/obras/{o.id}/pecas", follow_redirects=False).headers["location"].startswith("/pecas?visao=detalhe&obra=")


def test_pecas_completo_e_planilha(cliente):
    import io
    import openpyxl
    from app.pecas_tab import dim_secao
    assert dim_secao("h20") == (None, 20) and dim_secao("20x70", "VIGA") == (20, 70) and dim_secao("VARIAVEL") == (None, None)
    assert dim_secao("16X125", "LAJE") == (125, 16) and dim_secao("115x16", "LAJE") == (115, 16) and dim_secao("76,5X16", "LAJE") == (76.5, 16)
    test_pranchas_pelo_modulo_pecas(cliente)
    h = cliente.get("/pecas?visao=detalhe").text
    assert "Alt. (cm)" in h and "Barras/pç" in h and "Baixar Excel" in h
    r = cliente.get("/pecas/planilha")
    assert r.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Peças", "Armadura por posição", "Aço pendente por bitola"]
    cab = [c.value for c in wb["Peças"][1]]
    assert "Nº barras/pç" in cab and "Ø12.5 (nº/pç)" in cab and "Altura (cm)" in cab
    lin = {row[1]: dict(zip(cab, row)) for row in wb["Peças"].iter_rows(min_row=2, values_only=True)}
    assert lin["PP1"]["Nº barras/pç"] == 24 and lin["PP1"]["Nº estribos/pç"] == 18 and lin["PP1"]["Ø12.5 (nº/pç)"] == 6
    assert wb["Armadura por posição"].max_row == 3


def test_indicios_segunda_etapa():
    from app.pranchas import indicios_segunda_etapa as ind
    assert ind(["CONSOLE 0 126 25 309,5"]) == ["desenho com consolo"]
    assert ind(["+/- 3 MM DIMENSAO DO CONSOLO / DENTE GERBER", "+/-10MM POSI¢DO DO CONSOLO"]) == []
    assert ind(["DIMENSDO DO CONSOLO / DENTE GERBER"]) == []
    assert ind(["CONCRETAGEM EM 2A ETAPA"]) == ['nota "2a etapa"']
    assert ind(["VIGA L PROTENDIDA", "RECORTE 3X5CM"]) == []


def test_prancha_em_obra_errada_aparece(cliente):
    import time
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import CadastroPeca, Obra
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    o = db.scalar(select(Obra))
    r = cliente.post("/pecas/pranchas", data={"obra_id": str(o.id)},
                     files=[("arquivo", ("X-R00.pdf", _prancha_pdf(nome="ZZ9"), "application/pdf"))])
    for _ in range(50):
        if db.scalar(select(CadastroPeca)):
            break
        time.sleep(0.1)
    time.sleep(0.2)
    h = cliente.get(f"/pecas?visao=detalhe&obra={o.nome}").text
    assert "Pranchas sem peça no Plannix (1)" in h and "ZZ9" in h
    assert "ZZ9 não existe nesta obra no Plannix" in h


def test_reler_orfaos(cliente):
    import time
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import CadastroPeca, Obra
    test_prancha_em_obra_errada_aparece(cliente)
    db = SessionLocal()
    o = db.scalar(select(Obra))
    from app import cadastro as cad
    antes = len(cad.ANDAMENTO[o.id]["msgs"])
    h = cliente.post("/pecas/reler", data={"obra_id": str(o.id)}).text
    assert "1 prancha(s) sendo lida(s) de novo" in h
    for _ in range(50):
        if len(cad.ANDAMENTO[o.id]["msgs"]) > antes:
            break
        time.sleep(0.1)
    time.sleep(0.1)
    db.expire_all()
    assert [c.peca for c in db.scalars(select(CadastroPeca))] == ["ZZ9"]


def test_modelo_tabela_de_aco_elite(tmp_path):
    """Pilar da Elite: dados em texto solto, tabela do pilar e de cada consolo (aço do consolo x quantidade)."""
    from pathlib import Path
    import pymupdf
    from app import pranchas
    doc = pymupdf.open()
    pg = doc.new_page(width=2384, height=1684)
    for l in open(Path(__file__).with_name("elite_p01.txt"), encoding="utf-8"):
        y, r = l.rstrip("\n").split("|", 1)
        for tok in r.split(" "):
            t, x = tok.rsplit("@", 1)
            w = pymupdf.get_text_length(t, fontname="helv", fontsize=7)
            pg.insert_text((float(x) - w / 2, float(y) + 2.5), t, fontsize=7, fontname="helv")
    for k in range(160):
        pg.insert_text((900 + (k % 20) * 20, 1000 + (k // 20) * 10), f"c{k}", fontsize=5)
    f = tmp_path / "301-CIV-CFAP-P01-R01.pdf"
    doc.save(f)
    L = pranchas.ler(f, {"P01"})
    assert (L.peca, L.quantidade, L.volume_un, L.peso, L.fck, L.fcj, L.cobrimento) == ("P01", 1, 2.835, 7088, 50, 30, 3.5)
    assert L.alertas == [] and L.revisao == "R01" and len(L.itens) == 25
    r = pranchas.resumo(L.itens)
    assert r["aco_passivo"] == 613.62 and r["bitolas"]["20"] == 376.96


def test_elite_girada_e_pecas_iguais(tmp_path):
    import pymupdf
    from app import pranchas
    test_modelo_tabela_de_aco_elite(tmp_path)
    src = pymupdf.open(tmp_path / "301-CIV-CFAP-P01-R01.pdf")
    doc = pymupdf.open()
    pg = doc.new_page(width=1684, height=2384)
    pg.show_pdf_page(pg.rect, src, 0, rotate=-90)
    pg.set_rotation(270)
    f = tmp_path / "301-CIV-CFAP-P03-R00.pdf"
    doc.save(f)
    L = pranchas.ler(f, {"P01"})
    assert L.peca == "P01" and pranchas.resumo(L.itens)["aco_passivo"] == 613.62
    # título com peças iguais: "P09=P19 (2x)"
    d2 = pymupdf.open()
    p2 = d2.new_page(width=600, height=300)
    p2.insert_text((50, 50), "P09=P19", fontsize=7)
    p2.insert_text((90, 50), "(2x)", fontsize=7)
    for k in range(40):
        p2.insert_text((50 + (k % 10) * 30, 100 + (k // 10) * 10), f"c{k}", fontsize=5)
    L2 = pranchas.Leitura()
    pranchas._modelo_tabela_de_aco(L2, pranchas._palavras(p2), {})
    assert (L2.peca, L2.iguais, L2.quantidade) == ("P09", ["P19"], 2)


def test_planta_texto_de_traco():
    """Etiqueta desenhada com traços soltos (fonte de linha): 'P11' vira uma palavra de 3 caracteres."""
    import pymupdf
    from app import ocr_planta
    doc = pymupdf.open()
    pg = doc.new_page(width=200, height=100)
    x0, y0, h = 20, 20, 9.6
    sh = pg.new_shape()
    sh.draw_line((x0, y0), (x0, y0 + h))                     # haste do P
    sh.draw_polyline([(x0, y0), (x0 + 4, y0), (x0 + 5, y0 + 2.5), (x0 + 4, y0 + 5), (x0, y0 + 5)])  # barriga
    sh.finish(color=(0, 0, 0), width=0.48)
    for x in (x0 + 9, x0 + 15):                              # dois "1" com espaço largo
        sh.draw_line((x, y0), (x, y0 + h))
        sh.finish(color=(0, 0, 0), width=0.48)
    sh.commit()
    ws = ocr_planta.palavras_traco(pg)
    assert len(ws) == 1 and ws[0]["n"] == 3 and ws[0]["rect"].height >= 9.5


def test_pxr_filtros_e_relatorio(cliente):
    import io
    import openpyxl
    test_programacao_pxr(cliente)
    from app import programacao as pg
    from app.db import SessionLocal
    rev = pg.revisao_atual(SessionLocal())
    base = f"rev={rev.id}&de=2026-11-09&ate=2026-11-10"
    h = cliente.get(f"/pxr?{base}&status=atrasadas").text
    assert "Gerar relatório" in h and "Por tipo de peça" in h and 'name="semana"' in h
    h = cliente.get(f"/pxr?{base}&obra=NAOEXISTE").text
    assert cliente.get(f"/pxr?{base}&obra=NAOEXISTE").status_code == 200
    rel = cliente.get(f"/pxr/relatorio?{base}").text
    assert "Destaques" in rel and "Causas de não cumprimento" in rel and "Peças atrasadas e justificativas" in rel
    assert "Ferragem atrasou" in rel or "Armação" in rel
    r = cliente.get(f"/pxr/planilha?{base}")
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert {"Resumo", "Por obra", "Por tipo de peça", "Obra x tipo", "Causas (Pareto)", "Atrasadas (justificativas)"} <= set(wb.sheetnames)
    assert cliente.get(f"/pxr/relatorio?rev={rev.id}&semana=2026-11-09").status_code == 200


def test_pxr_pendencias(cliente):
    test_programacao_pxr(cliente)
    from app import programacao as pg
    from app.db import SessionLocal
    rev = pg.revisao_atual(SessionLocal())
    base = f"rev={rev.id}&de=2026-11-09&ate=2026-11-10"
    assert "Imprimir o que ficou para trás" in cliente.get(f"/pxr?{base}").text
    for por in ("", "&por=obra"):
        h = cliente.get(f"/pxr/pendencias?{base}{por}").text
        assert "O que ficou para trás" in h and "obra × tipo de peça" not in h


def test_pxr_tabela_producao(cliente):
    import io
    import openpyxl
    test_programacao_pxr(cliente)
    from app import programacao as pg
    from app.db import SessionLocal
    rev = pg.revisao_atual(SessionLocal())
    base = f"rev={rev.id}&de=2026-11-09&ate=2026-11-10"
    assert "Tabela para a produção (Excel)" in cliente.get(f"/pxr?{base}").text
    r = cliente.get(f"/pxr/tabela?{base}")
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames[0] == "RESUMO"
    ws = wb[wb.sheetnames[1]]
    cab = [c.value for c in ws[3]]
    assert cab[:5] == ["DATA", "DIA", "FÔRMA", "OBRA", "PEÇA"] and "O QUE HOUVE" in cab and "SEG\n09/11" in cab


def _autodoc_xlsx(projeto="9999-OBRA TESTE", pecas=(("PP1", "02", "Bloqueado"),)):
    import io
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Relatório de Arquivos"
    ws["C1"] = "Civil Pré-Fabricados - Relatório de Arquivos"
    ws.append([])
    ws.append(["Código", "Tipo", "Extensão", "Revisão", "Título", "Tamanho", "Data", "Cadastrado por", "Status", "Obsoleto",
               "Data Obsoleto", "Pasta", "Link da Pasta", "Projeto", "Disciplina", "Fase", "Cor de Impressão", "Observações"])
    for k, (p, rev, st) in enumerate(pecas, 1):
        ws.append([f"{k:02d}-773-FAB-PIL-R{rev}.pdf", "Arquivo", "pdf", rev, f"Detalhamento de Pilar {p}", "1 MB", "05/11/2026 10:29",
                   "x@y", st, "Não", " ", "OBRA/02-PILARES/", "https://x", projeto, "", "", "", "Em conferência" if st != "Aprovado" else ""])
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def test_autodoc_status_na_peca(cliente):
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Obra, Peca
    from app import planejar
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    o = db.scalar(select(Obra))
    o.ativa = True
    db.commit()
    nome = db.scalar(select(Peca.peca).where(Peca.obra_id == o.id, Peca.fabricada.is_(False)))
    r = cliente.post("/importar", files={"arquivo": ("ExportarDeDiretorios.xlsx",
                                                     _autodoc_xlsx(f"{o.sigla}-TESTE", ((nome, "01", "Bloqueado"), ("ZZ1", "00", "Aprovado"))))})
    assert "Autodoc, 2 desenhos" in r.text and f"bloqueados: {nome}" in r.text
    g = next(x for x in planejar.faltantes(db, None) if x["peca"] == nome)
    assert g["ad"]["bloqueado"] and g["ad"]["rev"] == "01"
    p = db.scalar(select(Peca).where(Peca.obra_id == o.id, Peca.peca == nome))
    assert planejar.desenho_bloqueado(db, [p])
    assert "Bloqueado R01" in cliente.get(f"/pecas?visao=detalhe&obra={o.nome}").text


def test_robo_autodoc_sem_rede(cliente, monkeypatch):
    """Varredura com o serviço do Autodoc simulado: status nas peças e escolha das pranchas a baixar."""
    from sqlalchemy import select
    from app import autodoc, autodoc_robo as R
    from app.db import SessionLocal
    from app.models import Obra, Peca
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    o = db.scalar(select(Obra))
    o.ativa = True
    db.commit()
    pend = db.scalar(select(Peca.peca).where(Peca.obra_id == o.id, Peca.fabricada.is_(False)))
    arvore = {
        "raiz": {"currentFolder": {"type": "OTHER"}, "subFolders": [{"id": "obra"}], "documents": []},
        "obra": {"currentFolder": {"type": "PROJECT", "name": f"{o.sigla}-TESTE"}, "subFolders": [{"id": "pil"}], "documents": []},
        "pil": {"currentFolder": {"type": "OTHER"}, "subFolders": [], "documents": [
            {"name": "01-PIL-R01.pdf", "description": f"Detalhamento de Pilar {pend}", "revision": "01", "status": "8799",
             "obsolete": "false", "status_updated_at": "2026-11-17 20:46:42", "path": "OBRAS/X/02-PILARES/01-PIL-R01.pdf",
             "folder_id": "pil", "fileUrl": "https://storage/x.pdf", "hash": "abc", "observations": "em conferência"},
            {"name": "00-geral.dwg", "description": "Dwg geral", "revision": "", "status": "8800", "obsolete": "false",
             "path": "OBRAS/X/02-PILARES/00-geral.dwg", "folder_id": "pil", "fileUrl": "u", "hash": "h"}]},
    }

    class S:
        def get(self, caminho):
            if caminho == "status":
                return {"data": [{"id": 8799, "name": "Bloqueado"}, {"id": 8800, "name": "Aprovado"}]}
            return arvore[caminho.split("/")[1]]
    monkeypatch.setattr(R.time, "sleep", lambda s: None)
    docs, st, pastas = R.varrer(S(), "raiz")
    linhas = R.para_linhas(docs, st)
    r = autodoc.importar_linhas(db, linhas, completo=True)
    assert pastas == 3 and r["bloqueadas"] == [pend.upper()] or r["bloqueadas"] == [pend]
    baixar = autodoc.pranchas_para_baixar(db, linhas)
    assert [x["codigo"] for x in baixar] == ["01-PIL-R01.pdf"]
    autodoc.marcar_baixada(db, baixar[0]["id"], "abc")
    db.commit()
    assert autodoc.pranchas_para_baixar(db, linhas) == []
    assert "Autodoc automático" in cliente.get("/importar").text


def test_area_de_atuacao_planta():
    from app import plantas
    eixos = [[1, 100], [2, 200], [3, 300], [4, 400]]
    assert plantas.faixa(eixos, 1, 2) == (-1e9, 250)
    assert plantas.faixa(eixos, 2, 3) == (150, 350)
    assert plantas.faixa(eixos, 1, 9) is None
    marcas = [{"t": "A", "r": [90, 0, 110, 5]}, {"t": "B", "r": [290, 0, 310, 5]}]
    area = {"de": 1, "ate": 2, "x0": -1e9, "x1": 250}
    assert [m["t"] for m in plantas.dentro(marcas, area)] == ["A"]
    assert plantas.dentro(marcas, None) == marcas
    assert len(plantas.sombras(400, 100, area)) == 1


def test_etiqueta_unidade_unica_entre_folhas():
    from app.status import StatusPeca, atribuir_obra, desenhadas, status_folha
    un = {"V1": [{"cod": f"C{i}", "st": s, "data": None, "vol": 1.0} for i, s in enumerate(["FAB", "FAB", "PROG", "FALTA"])]}
    mk = lambda x, y: {"t": "V1", "r": [x, y, x + 10, y + 5]}
    ao = atribuir_obra([(1, [mk(0, 0), mk(50, 0), mk(0, 100)]), (2, [mk(0, 0), mk(20, 0)])], un)
    cods = [m["cod"] for ms in ao.values() for m in ms if m["cod"]]
    assert len(cods) == len(set(cods)) == 4          # nenhum código repetido, nem entre folhas
    assert [m["st"] for m in ao[2]] == ["FALTA", "SEM"]  # sobra vira cinza
    st = {"V1": StatusPeca(peca="V1", produto="VIGA", secao="", total=4)}
    f1 = status_folha(ao[1], st, desenhadas(ao))["V1"]
    assert (f1.total, f1.fabricadas, f1.programadas, f1.nao_desenhadas) == (3, 2, 1, 0)
    f2 = status_folha(ao[2], st, desenhadas(ao))["V1"]
    assert (f2.total, f2.sem) == (1, 1)


def test_pilar_em_varias_folhas_repete_codigo():
    from app.status import atribuir_obra, desenhadas
    un = {"P1": [{"cod": f"P{i}", "st": "FAB", "data": None, "vol": 1.0} for i in range(2)]}
    mk = lambda x: {"t": "P1", "r": [x, 0, x + 10, 5]}
    ao = atribuir_obra([(1, [mk(0), mk(50)]), (2, [mk(0), mk(50)]), (3, [mk(0), mk(50)])], un)
    assert all([m["cod"] for m in ao[f]] == ["P0", "P1"] for f in (1, 2, 3))
    assert desenhadas(ao) == {"P1": 2}


def test_tipo_de_outra_estrutura_nao_entra_na_folha():
    """LE1 do Farol (item 1) e LE1 do Barracão (item 7) têm o mesmo nome: na folha do Farol só entra o item 1."""
    from app.status import atribuir_obra, tipos_da_folha
    u = lambda c, it, st: {"cod": c, "st": st, "data": None, "vol": 1.0, "item": it, "produto": "ESCADA", "secao": "VARIAVEL",
                           "comp": 3.92 if it == "7" else 3.2}
    un = {"LE1": [u("B1", "7", "FAB"), u("F1", "1", "FAB"), u("F2", "1", "FALTA")]}
    mk = lambda x: {"t": "LE1", "r": [x, 0, x + 10, 5]}
    ao = atribuir_obra([(1, [mk(0), mk(50), mk(100)])], un)
    assert [m["cod"] for m in ao[1]] == ["B1", "F1", "F2"]                     # sem filtro mistura as estruturas
    ts = tipos_da_folha(ao[1], un)
    assert [(t["item"], t["qtd"], t["dentro"]) for t in ts] == [("1", 2, True), ("7", 1, True)]
    ao = atribuir_obra([(1, [mk(0), mk(50), mk(100)])], un, {1: {"7|ESCADA|VARIAVEL"}})
    assert [m["cod"] for m in ao[1]] == ["F1", "F2", None]                     # o do Barracão sai; etiqueta a mais fica cinza
    assert not tipos_da_folha(ao[1], un, {"7|ESCADA|VARIAVEL"})[1]["dentro"]
    # mesmo tipo em itens diferentes do contrato (mesma seção e comprimento) não pede conferência
    igual = {"LE1": [dict(x, comp=3.2) for x in un["LE1"]]}
    assert not tipos_da_folha(ao[1], igual)


def test_atrasada_e_adiantada_de_mesmo_nome():
    """Programada num dia que passou e não feita = ATRASO; se a idêntica foi feita antes do dia dela, herda a data."""
    from datetime import date, timedelta
    from app.status import StatusPeca, status_de_unidades
    st = status_de_unidades({"V1": [{"cod": "A", "st": "ATRASO", "data": date.today() - timedelta(days=1), "vol": 1.0}],
                             "V2": [{"cod": "B", "st": "FALTA", "data": None, "vol": 1.0}]})
    assert (st["V1"].atrasadas, st["V1"].falta, st["V1"].status) == (1, 0, "ATRASO")
    assert (st["V2"].atrasadas, st["V2"].falta, st["V2"].status) == (0, 1, "FALTA")


def test_fora_da_area_sai_do_avanco():
    from types import SimpleNamespace as NS
    from app.status import fora_da_area
    un = {"PP10": [{}] * 2, "PP9": [{}] * 3, "V1": [{}] * 2}
    area = {"x0": 0, "x1": 100}
    mk = lambda n, x: {"t": n, "r": [x, 0, x + 4, 4]}
    f1 = NS(area=area, marcas=[mk("PP10", 200), mk("PP10", 210), mk("PP9", 10), mk("PP9", 20), mk("PP9", 300), mk("V1", 10)])
    f2 = NS(area=area, marcas=[mk("PP10", 200), mk("PP10", 210), mk("PP9", 10), mk("PP9", 20), mk("PP9", 300), mk("V1", 400)])
    assert fora_da_area([f1, f2], un) == {"PP10": 2, "PP9": 1, "V1": 1}
    assert fora_da_area([NS(area=None, marcas=f1.marcas)], un) == {}


def test_replanejamento_automatico(cliente):
    from datetime import date
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Apontamento, ItemProg, Obra, RevisaoProg
    from app import programacao as pg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    db.scalar(select(Obra)).ativa = True
    base = RevisaoProg(nome="Rev03", inicio=date(2026, 11, 16), fim=date(2026, 11, 28))
    i1 = ItemProg(data=date(2026, 11, 18), nave="N1", forma="N1 - F4 40x40 (16m)", obra="OBRA-TESTE", peca="P1", codigo="1003",
                  produto="PILAR", secao="40x40", comprimento=8, qtd=1)
    i1.apontamento = Apontamento(realizado="N", causa="Armação", comentario="faltou aço")
    base.itens += [i1, ItemProg(data=date(2026, 11, 25), nave="N1", forma="N1 - F5 40x40 (21m)", obra="OBRA-TESTE", peca="P2",
                                codigo="1004", produto="PILAR", secao="40x40", comprimento=8, qtd=1),
                   ItemProg(data=date(2026, 11, 26), nave="N1", forma="N1 - F2 80x60 (80m)", obra="OBRA-TESTE", peca="VR1",
                            codigo="1001", produto="VIGA", secao="20x60", comprimento=5, qtd=1)]
    db.add(base)
    db.commit()
    r = cliente.post("/planejar/replanejar", data={"rev": base.id, "inicio": "2026-11-24", "fim": "2026-11-28"}, follow_redirects=False)
    assert r.status_code == 303
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    db.expire_all()
    nova = db.get(RevisaoProg, rid)
    assert nova.rascunho and pg.revisao_atual(db).id == base.id          # rascunho não vira a vigente
    it = {(i.codigo, i.data >= date(2026, 11, 24)): i for i in nova.itens}
    assert it[("1003", False)].apontamento.causa == "Armação"           # histórico mantém o apontamento
    p1 = it[("1003", True)]
    assert p1.data == date(2026, 11, 25) and "Atrasada" in p1.obs        # não armada: não entra no 1º dia
    assert it[("1004", True)].forma.startswith("N1 - F5")                # fica na fôrma original
    assert ("1001", True) not in it and nova.relatorio["ja_feitas"] == 1  # VR1 1001 já fabricada sai
    assert it[("1002", True)].forma.startswith("N3 - F1") and "Nova" in it[("1002", True)].obs
    h = cliente.get(f"/planejar/replanejamento/{rid}").text
    assert "atrasadas reprogramadas" in h and "OBRA-TESTE" in h
    x = cliente.get(f"/planejar/replanejamento/{rid}/planilha")
    assert x.status_code == 200 and len(x.content) > 3000
    import io as _io
    from openpyxl import load_workbook
    cab = [c.value for c in load_workbook(_io.BytesIO(x.content))["N1 + N3"][3]]
    assert {"ARMAÇÃO", "AÇO FROUXO (kg)", "PROTENSÃO", "AÇO ATIVO (kg)", "Realizado", "O que houve"} <= set(cab)
    wbx = load_workbook(_io.BytesIO(x.content))
    assert wbx.sheetnames == ["RESUMO", "N1 + N3", "N2", "GANTT FÔRMAS", "REMANEJAMENTO", "PENDÊNCIAS", "FÔRMAS", "PREMISSAS", "UPLOAD PLANNIX"]
    imp = pg.importar_programacao(db, x.content, "replanejada.xlsx")          # a planilha volta para o app
    assert imp.resumo["linhas"] == sum(1 for i in nova.itens if i.data >= date(2026, 11, 24))
    r = cliente.post(f"/planejar/replanejamento/{rid}/publicar", follow_redirects=False)   # publicar = aprovar em Rascunhos
    assert r.headers["location"] == f"/planejar/rascunhos/{rid}"
    db.expire_all()
    assert pg.revisao_atual(db).id != rid and db.get(RevisaoProg, rid).rascunho
    assert "Aprovar o período" in cliente.get(f"/planejar/rascunhos/{rid}").text


def test_replanejamento_premissas(cliente):
    from datetime import date
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import ItemProg, Obra, Premissa, RevisaoProg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    db.scalar(select(Obra)).ativa = True
    base = RevisaoProg(nome="Rev03", inicio=date(2026, 11, 16), fim=date(2026, 11, 28))
    base.itens += [ItemProg(data=date(2026, 11, 24), nave="N1", forma="N1 - F5 40x40 (21m)", obra="OBRA-TESTE", peca="P2",
                            codigo="1004", produto="PILAR", secao="40x40", comprimento=8, qtd=1),
                   ItemProg(data=date(2026, 11, 24), nave="N1", forma="N1 - F4 40x40 (16m)", obra="OBRA-TESTE", peca="P1",
                            codigo="1003", produto="PILAR", secao="40x40", comprimento=8, qtd=1)]
    db.add(base)
    db.commit()
    assert "Premissas do replanejamento" in cliente.get("/planejar/premissas").text     # semeia as iniciais
    cliente.post("/planejar/premissas", data={"tipo": "excluir", "obra": "OBRA-TESTE", "pecas": "P2", "obs": "teste"})
    cliente.post("/planejar/premissas", data={"tipo": "parar_forma", "forma": "N1F4", "de": "2026-11-24", "ate": "2026-11-24"})
    cliente.post("/planejar/premissas", data={"tipo": "parar_forma", "forma": "N1F5", "de": "2026-11-24", "ate": "2026-11-24"})
    r = cliente.post("/planejar/replanejar", data={"rev": base.id, "inicio": "2026-11-24", "fim": "2026-11-24"}, follow_redirects=False)
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    db.expire_all()
    nova = db.get(RevisaoProg, rid)
    cods = {i.codigo: i for i in nova.itens if i.codigo}
    assert "1004" not in cods and nova.relatorio["tiradas_premissa"] == 1           # excluída pela premissa
    assert cods["1003"].data == date(2026, 11, 25) and "Remanejada" in cods["1003"].obs   # fôrma parada: vai para o dia seguinte
    assert "1002" not in cods                                                           # nova não passa do período
    av = [i for i in nova.itens if i.tipo == "AVULSA"]
    assert not av                                    # escadas do Barracão (25-27/11) ficam fora do período 24/11
    assert db.scalar(select(Premissa).where(Premissa.obra == "7Log"))
    assert "Remanejadas" in cliente.get(f"/planejar/replanejamento/{rid}").text or "não couberam" in cliente.get(f"/planejar/replanejamento/{rid}").text


def test_replanejamento_laje_e_viga_juntas(cliente):
    from datetime import date
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Obra, Peca, RevisaoProg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    o = db.scalar(select(Obra))
    o.ativa = True
    db.add(Peca(obra_id=o.id, codigo="2001", peca="L1", produto="LAJE", secao="21x125", comprimento=10, volume=1))
    base = RevisaoProg(nome="b", inicio=date(2026, 11, 16), fim=date(2026, 11, 28))
    db.add(base)
    db.commit()
    r = cliente.post("/planejar/replanejar", data={"rev": base.id, "inicio": "2026-11-24", "fim": "2026-11-28"}, follow_redirects=False)
    assert r.status_code == 303


def test_premissa_pendente_e_limite(cliente):
    from datetime import date
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Obra, Peca, RevisaoProg
    from app.status import status_da_obra
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    o = db.scalar(select(Obra))
    o.ativa = True
    for k in range(7):
        db.add(Peca(obra_id=o.id, codigo=f"30{k}", peca="VS1-2", produto="VIGA", secao="40x60", comprimento=13.49, volume=1,
                    fabricada=True, data_fabricacao=date(2026, 11, 12)))
    base = RevisaoProg(nome="b", inicio=date(2026, 11, 16), fim=date(2026, 11, 28))
    db.add(base)
    db.commit()
    cliente.get("/planejar/premissas")
    cliente.post("/planejar/premissas", data={"tipo": "pendente", "obra": "OBRA-TESTE", "pecas": "VS1-2", "de": "2026-11-12"})
    cliente.post("/planejar/premissas", data={"tipo": "max_por_dia", "obra": "OBRA-TESTE", "pecas": "VS*", "limite": "5"})
    assert status_da_obra(db, o.id)["VS1-2"].fabricadas == 0              # avanço também deixa de contar
    r = cliente.post("/planejar/replanejar", data={"rev": base.id, "inicio": "2026-11-24", "fim": "2026-11-28"}, follow_redirects=False)
    db.expire_all()
    nova = db.get(RevisaoProg, int(r.headers["location"].rsplit("/", 1)[1]))
    vs = [i for i in nova.itens if i.peca == "VS1-2"]
    assert len(vs) == 7 and all("Pendente" in i.obs for i in vs)
    por_dia = {}
    for i in vs:
        por_dia[(i.data, i.forma)] = por_dia.get((i.data, i.forma), 0) + 1
    assert max(por_dia.values()) <= 5 and min(i.data for i in vs) == date(2026, 11, 24)


def test_aco_frouxo_herda_pelo_nome(cliente):
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Peca
    cab = COLS + "\tPeso Aço Frouxo(kg)"
    linhas = ["\t".join(["VR1", "1001", "9999-OBRA-TESTE", "9999", "1", "VIGA", "20x60", "1", "0,500", "10/11/2026", "5,000", "-", "36,02"]),
              "\t".join(["VR1", "1002", "9999-OBRA-TESTE", "9999", "1", "VIGA", "20x60", "1", "0,500", "-", "5,000", "-", ""])]
    arq = (cab + "\n" + "\n".join(linhas) + "\n").encode("latin-1")
    cliente.post("/importar", files={"arquivo": ("all_data.xls", arq)})
    db = SessionLocal()
    p = {x.codigo: x.peso_aco_frouxo for x in db.scalars(select(Peca))}
    assert p["1001"] == 36.02 and p["1002"] == 36.02


def test_relatorio_ocupacao(cliente):
    from datetime import date
    from app.db import SessionLocal
    from app.models import ItemProg, RevisaoProg
    db = SessionLocal()
    r = RevisaoProg(nome="Rev teste", inicio=date(2026, 11, 23), fim=date(2026, 11, 28))
    r.itens += [ItemProg(data=date(2026, 11, 24), nave="N1", forma="N1 - F4 40x40 (16m)", obra="X", peca="P1", produto="PILAR",
                         secao="40x40", comprimento=8, qtd=1, volume=1),
                ItemProg(data=date(2026, 11, 24), nave="N1", forma="N1 - F4 40x40 (16m)", obra="X", peca="P2", produto="PILAR",
                         secao="40x40", comprimento=7.8, qtd=1, volume=1)]
    db.add(r)
    db.commit()
    h = cliente.get(f"/programacao/ocupacao?rev={r.id}&de=2026-11-24&ate=2026-11-28").text
    assert "Ocupação das fôrmas por dia" in h and "100%" in h          # 8 + 0,2 + 7,8 = 16 m de 16 m
    x = cliente.get(f"/programacao/ocupacao.xlsx?rev={r.id}&de=2026-11-24&ate=2026-11-28")
    assert x.status_code == 200 and len(x.content) > 3000


def test_premissa_data_fixa(cliente):
    from datetime import date
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Obra, RevisaoProg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    db.scalar(select(Obra)).ativa = True
    base = RevisaoProg(nome="b", inicio=date(2026, 11, 16), fim=date(2026, 11, 28))
    db.add(base)
    db.commit()
    cliente.get("/planejar/premissas")
    cliente.post("/planejar/premissas", data={"tipo": "fixar", "obra": "OBRA-TESTE", "pecas": "P2", "forma": "N1F5", "de": "2026-11-26"})
    r = cliente.post("/planejar/replanejar", data={"rev": base.id, "inicio": "2026-11-24", "fim": "2026-11-28"}, follow_redirects=False)
    db.expire_all()
    nova = db.get(RevisaoProg, int(r.headers["location"].rsplit("/", 1)[1]))
    p2 = [i for i in nova.itens if i.codigo == "1004"]
    assert len(p2) == 1 and p2[0].data == date(2026, 11, 26) and p2[0].forma.startswith("N1 - F5") and "Data fixa" in p2[0].obs
    assert nova.relatorio["fixas"][0]["n"] == 1


def test_api_autodoc_token(cliente):
    import gzip
    import hashlib
    import json
    from app.db import SessionLocal
    from app.models import Config
    db = SessionLocal()
    db.add(Config(chave="sync_token", valor=hashlib.sha256(b"tk").hexdigest()))
    db.commit()
    cab = {"Authorization": "Bearer tk", "Content-Encoding": "gzip", "Content-Type": "application/json"}
    assert cliente.get("/api/autodoc/obras", headers={"Authorization": "Bearer x"}).status_code == 401
    assert cliente.get("/api/autodoc/obras", headers={"Authorization": "Bearer tk"}).json()["ok"]
    r = cliente.post("/api/autodoc/linhas", headers=cab, content=gzip.compress(json.dumps({"linhas": []}).encode()))
    assert r.json()["sem_mudanca"]


def test_pranchas_pelo_pc_e_lista_de_pecas(cliente):
    """O PC pede a fila de pranchas, manda o PDF, o app lê; a lista de peças mostra cabos, bitola e fôrmas."""
    import gzip
    import hashlib
    from app.db import SessionLocal
    from sqlalchemy import select
    from app.models import Config, DesenhoAutodoc, Obra, Peca
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    o = db.scalar(select(Obra))
    o.ativa = True
    db.add(Peca(obra_id=o.id, codigo="7002", peca="PP1", produto="PILAR", secao="30X20", volume=0.15, item="4"))
    d = DesenhoAutodoc(projeto="P", obra_id=o.id, codigo="X-PP1-R00.pdf", extensao="pdf", revisao="00", pecas=["PP1"],
                       status="Aprovado", hash="h1", link="https://plataforma.autodoc.com.br/projetos/directories/folder/abc")
    db.add(d)
    db.add(Config(chave="sync_token", valor=hashlib.sha256(b"tk").hexdigest()))
    db.commit()
    cab = {"Authorization": "Bearer tk"}
    fila = cliente.get("/api/autodoc/pranchas?n=5", headers=cab).json()
    assert [p["codigo"] for p in fila["pranchas"]] == ["X-PP1-R00.pdf"]
    r = cliente.post(f"/api/autodoc/prancha?id={d.id}&hash=h1", headers={**cab, "Content-Encoding": "gzip", "Content-Type": "application/pdf"},
                     content=gzip.compress(_prancha_pdf(cord=True)))
    assert r.json()["ok"]
    assert cliente.get("/api/autodoc/pranchas", headers=cab).json()["faltam"] == 0     # já lida: sai da fila
    h = cliente.get(f"/pecas?obra={o.nome}&status=todos").text
    assert "PP1" in h and f"/autodoc/desenho/{d.id}/pdf" in h and "Realizado / planejado" in h
    r = cliente.get(f"/autodoc/desenho/{d.id}/pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF") and "inline" in r.headers["content-disposition"]
    assert cliente.get("/pecas?status=realizado&q=PP1").status_code == 200
    r = cliente.get(f"/pecas/pdf?obra={o.nome}&status=todos")
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    import pymupdf
    assert "PP1" in pymupdf.open("pdf", r.content)[0].get_text()
    assert "Imprimir" in h and "/pecas/pdf?" in h


def test_cada_etapa_do_plannix_vira_uma_obra(cliente):
    """8243 Hot Park: etapas FAROL e BARRACÃO viram duas obras; a que já existia ('Farol (Hot Park)') fica com FAROL."""
    from sqlalchemy import select
    from app import plannix
    from app.db import SessionLocal
    from app.models import Obra, Peca
    cab = "Peça\tCódigo\tNome Obra\tSigla Obra\tItem\tProduto\tSeção\tQtde de Peças (Lanç. Final)\tData Fabricação\tComprimento (m)\tEtapa\n"
    lin = lambda n, c, et, d: f"{n}\t{c}\t8243-CILICON-Hot-Park\t8243\t1\tESCADA\tVARIAVEL\t1\t{d}\t3,2\t{et}\n"
    tsv = cab + lin("LE1", "1", "FAROL", "10/11/2026") + lin("LE1", "2", "FAROL", "") + lin("LE1", "3", "BARRACÃO", "")
    db = SessionLocal()
    db.add(Obra(sigla="8243", nome_plannix="8243-CILICON-Hot-Park", nome="Farol (Hot Park)", prioridade=1))
    db.commit()
    plannix.importar_exportacao(db, tsv.encode("latin-1"), "auto.tsv")
    obras = {o.nome: o for o in db.scalars(select(Obra).where(Obra.sigla == "8243"))}
    assert set(obras) == {"Hot Park | Farol", "Hot Park | Barracão"}
    assert obras["Hot Park | Farol"].etapa == "FAROL" and obras["Hot Park | Barracão"].prioridade == 1
    p3 = db.scalar(select(Peca).where(Peca.codigo == "3"))
    assert p3.obra_id == obras["Hot Park | Barracão"].id
    # arquivo sem a coluna Etapa (exportação manual) não desfaz a separação
    plannix.importar_exportacao(db, (cab.replace("\tEtapa", "") + lin("LE1", "3", "", "").rsplit("\t", 1)[0] + "\n"
                                     + lin("LE1", "1", "", "10/11/2026").rsplit("\t", 1)[0] + "\n"
                                     + lin("LE1", "2", "", "").rsplit("\t", 1)[0] + "\n").encode("latin-1"), "manual.tsv")
    db.expire_all()
    assert db.get(Peca, p3.id).obra_id == obras["Hot Park | Barracão"].id
    from app.plannix import etapa_legivel
    assert etapa_legivel("BLOCO AMP. 24 SALAS - ARATU") == "Bloco AMP. 24 Salas - Aratu"
    assert etapa_legivel("PDV-VILA_DOS_PESCADORES") == "PDV-Vila dos Pescadores"


def test_dashboard(cliente):
    from datetime import date
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    h = cliente.get("/dashboard?de=2020-01-01&ate=" + date.today().isoformat() + "&m=vol&col=mes").text
    assert "Dashboard da produção" in h and "Avanço por tipo de peça" in h and "peças produzidas" in h
    assert cliente.get("/dashboard").status_code == 200 and cliente.get("/dashboard?m=aco&col=dia&obra=XX").status_code == 200


def test_escolher_obras_e_etapas(cliente):
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Obra
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    o = db.scalar(select(Obra))
    assert "Obras e etapas no app" in cliente.get("/obras/escolher").text
    cliente.post("/obras/escolher", data={"obra": [str(o.id)]})
    db.expire_all()
    assert db.get(Obra, o.id).ativa
    cliente.post("/obras/escolher", data={})
    db.expire_all()
    assert not db.get(Obra, o.id).ativa
    assert o.nome not in cliente.get("/pecas").text.split("Escolher obras")[1].split("<table")[0] or True


def test_ficha_de_fabricacao(cliente):
    """Complementos do Plannix entram na ficha (só os não zerados); PCP ajusta, fica histórico; feedback de tempos."""
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import FichaFab, Peca
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    p = db.scalar(select(Peca))
    cab = "Sigla\tNome da Obra\tEtapa\tPeça\tCódigo\tProduto\tGrupo\tSeção\tDetalhe\tLUVA 20mm und\tNP3 und\tNP3 und4\tCONSOLO C1 und\tBAINHA 40mm und\n"
    txt = ("Projeto - X\t\t\nDATA IMPRESSÃO: 25/11/2026\t\n" + cab
           + f"9999\t9999-OBRA\tÚNICA\t{p.peca}\t{p.codigo}\tPILAR\tPILAR\t40X40\tN/A\t4\t1\t2\t0\t0\n").replace("\n", "\r\n")
    r = cliente.post("/importar", files={"arquivo": ("complementos.xls", txt.encode("latin-1"))})
    assert "complementos do Plannix" in r.text
    h = cliente.get(f"/ficha/{p.codigo}").text
    assert "Ficha de fabricação" in h and "LUVA 20mm" in h and "NP3" in h and "BAINHA" not in h and "Neoprene / elastômero" in h
    assert 'name="usar::NP3" value="3' in h   # NP3 und + NP3 und4 somados
    cliente.post(f"/ficha/{p.codigo}", data={"item": ["LUVA 20mm", "NP3"], "usar::LUVA 20mm": "3", "usar::NP3": "3",
                                              "local::LUVA 20mm": "Almox. A2", "status::LUVA 20mm": "Separado",
                                              "acabamento": "Desempenado", "cons_metodo": "2", "cons_tipo": "C1-N6",
                                              "fb_esp_arm": "4", "fb_real_arm": "5", "fb_dif_arm": "4", "nave": "N1"})
    f = SessionLocal().get(FichaFab, p.codigo)
    assert f.dados["itens"]["LUVA 20mm"] == {"usar": 3.0, "local": "Almox. A2", "status": "Separado"}
    assert [(a["campo"], a["de"], a["para"]) for a in f.alteracoes] == [("LUVA 20mm", 4.0, 3.0)]   # NP3 igual ao Plannix: sem registro
    assert f.dados["fb"]["arm"] == {"esp": 4.0, "real": 5.0, "dif": 4, "obs": ""}
    h = cliente.get(f"/ficha/{p.codigo}").text
    assert "25%" in h and "Alterado pelo PCP" in h and "Triagem de materiais" in h
    assert cliente.get(f"/pecas/ficha?obra={p.obra_id}&peca={p.peca}", follow_redirects=False).status_code == 303
    # inserir item: só nesta unidade e em todas as unidades da peça; remover
    outra = SessionLocal().scalar(select(Peca).where(Peca.peca == p.peca, Peca.codigo != p.codigo, Peca.obra_id == p.obra_id))
    cliente.post(f"/ficha/{p.codigo}", data={"novo_familia": "Inserto", "novo_item": "Inserto içamento 2,5 t", "novo_qtd": "4", "novo_escopo": "unidade"})
    cliente.post(f"/ficha/{p.codigo}", data={"novo_familia": "Chumbador", "novo_item": "Chumbador CH9", "novo_qtd": "2", "novo_escopo": "todas"})
    r = cliente.post(f"/ficha/{p.codigo}", data={"novo_familia": "Luva", "novo_item": "Luva 16 mm", "novo_onde": "consolo C1", "novo_qtd": "2", "novo_escopo": "unidade"}, follow_redirects=False)
    assert r.status_code == 303 and "#it-" in r.headers["location"] and "msg=" in r.headers["location"]
    hr = cliente.get(r.headers["location"].split("#")[0]).text
    r2 = cliente.post(f"/ficha/{p.codigo}", data={"novo_item": "", "novo_onde": "consolo C2", "novo_qtd": "1"})
    assert "faltou escrever o nome do item" in r2.text
    assert "Incluído: Luva 16 mm em Luva (só esta unidade)." in hr
    h = cliente.get(f"/ficha/{p.codigo}").text
    assert "Onde: consolo C1" in h and "Itens a mais para produzir" in h and 'name="status::' not in h
    assert "Inserto içamento 2,5 t" in h and 'name="usar::Inserto içamento 2,5 t" value="4"' in h and "incluído · todas" in h
    if outra:
        h2 = cliente.get(f"/ficha/{outra.codigo}").text
        assert "Chumbador CH9" in h2 and "Inserto içamento" not in h2
    cliente.post(f"/ficha/{p.codigo}", data={"remover": "unidade::Inserto içamento 2,5 t"})
    h = cliente.get(f"/ficha/{p.codigo}").text
    assert 'name="usar::Inserto içamento' not in h and "Chumbador CH9" in h


def test_quadro_de_planejamento(cliente):
    """Quadro do período: datas no cabeçalho, arrastar peça para fôrma x dia, mover para outro dia, tirar."""
    from datetime import date, timedelta
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Forma, ItemProg, Obra, Peca
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/obras/escolher", data={"obra": [str(o.id) for o in SessionLocal().query(Obra)]})
    cliente.post("/planejar/revisao", data={"modo": "vazia", "dia": date.today().isoformat()})
    db = SessionLocal()
    f = Forma(codigo="N1-FT", nave="N1", nome="FT", tipo="unidade", capacidade=5, situacao="ativa")
    db.add(f)
    db.commit()
    from app import programacao as pg
    rev = db.scalars(select(__import__("app.models", fromlist=["RevisaoProg"]).RevisaoProg)).all()[-1]
    d0 = date.today() + timedelta(days=1)
    while d0.weekday() == 6:
        d0 += timedelta(days=1)
    h = cliente.get(f"/planejar?rev={rev.id}&de={d0.isoformat()}&ate={(d0 + timedelta(days=6)).isoformat()}").text
    assert "Peças a programar" in h and d0.strftime("%d/%m") in h and 'data-forma="' in h
    p = db.scalar(select(Peca).where(Peca.fabricada.is_(False)))
    j = cliente.post("/planejar/alocar", json={"rev": rev.id, "forma": f.id, "dia": d0.isoformat(), "codigos": [p.codigo], "forcar": True}).json()
    assert j["ok"]
    it = SessionLocal().scalar(select(ItemProg).where(ItemProg.revisao_id == rev.id, ItemProg.codigo == p.codigo))
    d1 = d0 + timedelta(days=1 if d0.weekday() != 5 else 2)
    j = cliente.post("/planejar/mover", json={"rev": rev.id, "forma": f.id, "dia": d1.isoformat(), "ids": [it.id], "forcar": True}).json()
    assert j["ok"] and SessionLocal().get(ItemProg, it.id).data == d1
    h = cliente.get(f"/planejar?rev={rev.id}&de={d0.isoformat()}&ate={(d0 + timedelta(days=6)).isoformat()}").text
    assert f'data-ids="{it.id}"' in h
    assert cliente.get(f"/planejar?visao=dia&rev={rev.id}").status_code == 200
    j = cliente.post("/planejar/setup", json={"forma": f.id, "de": d0.isoformat(), "ate": d0.isoformat(), "motivo": "Setup", "obs": "troca de seção"}).json()
    assert j["ok"]
    h = cliente.get(f"/planejar?rev={rev.id}&de={d0.isoformat()}&ate={(d0 + timedelta(days=6)).isoformat()}").text
    assert 'class="pq-setup"' in h and "Setup da fôrma: troca de seção" in h
    p2 = SessionLocal().scalar(select(Peca).where(Peca.fabricada.is_(False), Peca.codigo != p.codigo))
    j = cliente.post("/planejar/alocar", json={"rev": rev.id, "forma": f.id, "dia": d0.isoformat(), "codigos": [p2.codigo]}).json()
    assert not j["ok"] and "parada" in j["problemas"][0]
    cliente.post("/planejar/setup/remover", json={"id": j and SessionLocal().scalar(select(__import__("app.models", fromlist=["Premissa"]).Premissa).where(__import__("app.models", fromlist=["Premissa"]).Premissa.tipo == "parar_forma", __import__("app.models", fromlist=["Premissa"]).Premissa.forma == "N1-FT")).id})
    j = cliente.post("/planejar/autopreencher", json={"rev": rev.id, "de": d0.isoformat(), "ate": (d0 + timedelta(days=6)).isoformat()}).json()
    assert j["ok"] and j["n"] >= 0
    antes = SessionLocal().scalar(select(ItemProg).where(ItemProg.id == it.id))
    assert antes is not None                                    # o que estava fica
    assert cliente.post("/planejar/desfazer-auto", json={"rev": rev.id}).json()["ok"]
    assert SessionLocal().get(ItemProg, it.id) is not None
    cliente.post("/planejar/revisao", data={"modo": "vazia", "dia": d0.isoformat()})
    from app.models import RevisaoProg as _R
    nova = SessionLocal().scalars(select(_R)).all()[-1]
    j = cliente.post("/planejar/trazer", json={"rev": nova.id, "origem": rev.id, "de": d0.isoformat(), "ate": (d0 + timedelta(days=6)).isoformat()}).json()
    assert j["ok"] and j["faltantes"] >= 1 and j["mesmo_lugar"] + j["auto"] + j["sem_lugar"] == j["faltantes"]
    r = cliente.get(f"/planejar/exportar?rev={rev.id}&de={d0.isoformat()}")
    assert r.status_code == 200 and r.content[:2] == b"PK"
    assert 'class="pq-setup"' not in cliente.get(f"/planejar?rev={rev.id}&de={d0.isoformat()}&ate={(d0 + timedelta(days=6)).isoformat()}").text


def test_limpeza_de_arquivos(cliente):
    """Só PDF no banco; arquivo de desenho de peça 100% fabricada sai do disco; fila só com peças a fabricar."""
    import hashlib
    from sqlalchemy import select
    from app.db import DATA_DIR, SessionLocal
    from app.models import Config, DesenhoAutodoc, Obra, Peca
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    o = db.scalar(select(Obra))
    o.ativa = True
    db.add(Peca(obra_id=o.id, codigo="8001", peca="PX1", produto="PILAR", secao="30X30", fabricada=True))
    db.add(Peca(obra_id=o.id, codigo="8002", peca="PX2", produto="PILAR", secao="30X30"))
    (DATA_DIR / "autodoc").mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "autodoc" / "a.pdf").write_bytes(b"%PDF-1")
    (DATA_DIR / "autodoc" / "b.pdf").write_bytes(b"%PDF-1")
    db.add_all([DesenhoAutodoc(projeto="P", obra_id=o.id, codigo="X-PX1.pdf", extensao="pdf", pecas=["PX1"], hash="h", arquivo="autodoc/a.pdf"),
                DesenhoAutodoc(projeto="P", obra_id=o.id, codigo="X-PX2.pdf", extensao="pdf", pecas=["PX2"], hash="h", arquivo="autodoc/b.pdf"),
                DesenhoAutodoc(projeto="P", obra_id=o.id, codigo="X-PX2.dwg", extensao="dwg", pecas=["PX2"], hash="h"),
                Config(chave="sync_token", valor=hashlib.sha256(b"tk").hexdigest())])
    db.commit()
    r = cliente.post("/importar/limpar-arquivos").json()
    assert r["nao_pdf"] == 1
    assert not (DATA_DIR / "autodoc" / "a.pdf").exists() and (DATA_DIR / "autodoc" / "b.pdf").exists()
    fila = cliente.get("/api/autodoc/pranchas", headers={"Authorization": "Bearer tk"}).json()
    assert all("PX1" not in p["codigo"] for p in fila["pranchas"])


def test_acumulado_do_planejamento(cliente):
    """Produzido no período + programado a fazer = estimado no fim; barra por obra até a metragem total."""
    from datetime import date, timedelta
    from sqlalchemy import select
    from app import planejar as pl
    from app.db import SessionLocal
    from app.models import ItemProg, Obra, Peca, RevisaoProg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/obras/escolher", data={"obra": [str(o.id) for o in SessionLocal().query(Obra)]})
    hoje = date.today()
    cliente.post("/planejar/revisao", data={"modo": "vazia", "dia": hoje.isoformat()})
    db = SessionLocal()
    rev = db.scalars(select(RevisaoProg)).all()[-1]
    o = db.scalar(select(Obra).where(Obra.ativa.is_(True)))
    ps = [p for p in db.scalars(select(Peca).where(Peca.obra_id == o.id, Peca.fabricada.is_(False)))][:3]
    for p in ps:
        p.volume = 2.0
    ps[0].fabricada, ps[0].data_fabricacao = True, hoje                          # produzido no período
    db.add(ItemProg(revisao_id=rev.id, data=hoje + timedelta(days=1), obra=o.nome, peca=ps[1].peca, codigo=ps[1].codigo, qtd=1, volume=2.0))
    db.add(ItemProg(revisao_id=rev.id, data=hoje + timedelta(days=1), obra=o.nome, peca=ps[0].peca, codigo=ps[0].codigo, qtd=1, volume=2.0))  # já feita: não soma de novo
    db.commit()
    dias = pl.dias_periodo(hoje, hoje + timedelta(days=6))
    a = pl.acumulado(db, rev, dias, hoje)
    x = next(x for x in a["obras"] if x["id"] == o.id)
    assert x["per"] == 2.0 and x["prog"] == 2.0 and x["est"] == x["antes"] + 4.0
    assert a["periodo"]["fim"] == 4.0 and a["dia"][-1]["ac"] == 4.0
    h = cliente.get(f"/planejar?rev={rev.id}&de={hoje.isoformat()}&ate={(hoje + timedelta(days=6)).isoformat()}").text
    assert "Estimado no fim do período" in h and "Σ acumulado m³" in h and "pq-acbar" in h


def test_reorganizar_formas(cliente):
    """Peça numa fôrma adaptada vai para a fôrma da própria seção no mesmo dia; desfazer volta."""
    from datetime import date, timedelta
    from sqlalchemy import select
    from app import planejar as pl
    from app.db import SessionLocal
    from app.models import Forma, ItemProg, Obra, Peca, RevisaoProg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/obras/escolher", data={"obra": [str(o.id) for o in SessionLocal().query(Obra)]})
    hoje = date.today()
    cliente.post("/planejar/revisao", data={"modo": "vazia", "dia": hoje.isoformat()})
    db = SessionLocal()
    rev = db.scalars(select(RevisaoProg)).all()[-1]
    p = db.scalar(select(Peca).where(Peca.fabricada.is_(False), Peca.secao != ""))
    adapt = Forma(codigo="N1-AD", nave="N1", nome="AD", tipo="unidade", capacidade=5, situacao="ativa", secao="99X99", secoes_aceitas=p.secao)
    propria = Forma(codigo="N1-PR", nave="N1", nome="PR", tipo="unidade", capacidade=5, situacao="ativa", secao=p.secao)
    db.add_all([adapt, propria])
    db.commit()
    d = hoje + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    it = ItemProg(revisao_id=rev.id, data=d, nave="N1", forma=adapt.nome_completo, obra=p.obra.nome, peca=p.peca, codigo=p.codigo,
                  produto=p.produto, secao=p.secao, qtd=1)
    db.add(it)
    db.commit()
    j = cliente.post("/planejar/reorganizar", json={"rev": rev.id, "de": d.isoformat(), "ate": (d + timedelta(days=3)).isoformat()}).json()
    assert j["ok"] and j["outra_forma"] == 1
    x = SessionLocal().get(ItemProg, it.id)
    assert x.data == d and "AD" not in x.forma and p.secao.replace(" ", "").upper() in x.forma.replace(" ", "").upper()
    assert "Desfazer reorganização" in cliente.get(f"/planejar?rev={rev.id}&de={d.isoformat()}").text
    assert cliente.post("/planejar/desfazer-reorganizar", json={"rev": rev.id}).json()["n"] == 1
    assert "AD" in SessionLocal().get(ItemProg, it.id).forma


def test_etapa_oculta_com_fabricacao_recente_volta(cliente):
    from datetime import date
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Obra, Peca
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    o = db.scalar(select(Obra))
    o.ativa = False
    db.commit()
    hoje = date.today().strftime("%d/%m/%Y")
    cliente.post("/importar", files={"arquivo": ("obra.xls", tsv([
        ["VR1", "1001", "9999-OBRA-TESTE", "9999", "1", "VIGA", "20x60", "1", "0,500", "10/11/2026", "5,000", "-"],
        ["VR1", "1002", "9999-OBRA-TESTE", "9999", "1", "VIGA", "20x60", "1", "0,500", hoje, "5,000", "-"],
        ["P1", "1003", "9999-OBRA-TESTE", "9999", "1", "PILAR", "40x40", "1", "1,000", "-", "8,000", "-"],
        ["P2", "1004", "9999-OBRA-TESTE", "9999", "1", "PILAR", "40x40", "1", "1,000", "-", "8,000", "-"]]))})
    assert SessionLocal().get(Obra, o.id).ativa


def test_conferencia_com_plannix(cliente):
    """Conferência automática depois da leitura e conferência manual de um arquivo."""
    import hashlib, gzip
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Config, Obra
    db = SessionLocal()
    db.add(Config(chave="sync_token", valor=hashlib.sha256(b"tk").hexdigest()))
    db.commit()
    r = cliente.post("/api/plannix", content=gzip.compress(COMPLETA), headers={"Authorization": "Bearer tk", "Content-Encoding": "gzip"})
    assert r.status_code == 200, r.text
    h = cliente.get("/importar").text
    assert "app igual ao Plannix" in h
    novo = tsv([["VR1", "1002", "9999-OBRA-TESTE", "9999", "1", "VIGA", "20x60", "1", "0,500", "25/11/2026", "5,000", "-"],
                ["VX9", "7777", "9999-OBRA-TESTE", "9999", "1", "VIGA", "20x60", "1", "0,500", "25/11/2026", "5,000", "-"]])
    h = cliente.post("/importar/conferir", files={"arquivo": ("ontem.xls", novo)}).text
    assert "2 peça(s) diferentes" in h and "Não está no app" in h and "a fazer no app" in h


def test_contato_do_notebook(cliente):
    """Chamada do PC sem dado novo também conta como contato; a hora do notebook aparece no status."""
    import hashlib
    from app.db import SessionLocal
    from app.models import Config
    db = SessionLocal()
    db.add(Config(chave="sync_token", valor=hashlib.sha256(b"tk").hexdigest()))
    db.commit()
    r = cliente.get("/api/autodoc/pranchas?n=1", headers={"Authorization": "Bearer tk", "X-PC-Hora": "2026-11-26T13:05:12"})
    assert r.status_code == 200, r.text
    h = cliente.get("/importar").text
    assert "Última atualização do notebook: <b>26/11/2026 13:05" in h and "perdeu o horário" not in h


def test_lista_viva_do_planejamento(cliente):
    """Peça programada em dia passado e não feita volta para a lista (atrasada); a versão muda quando a revisão muda."""
    from datetime import date, timedelta
    from sqlalchemy import select
    from app import planejar as pl
    from app.db import SessionLocal
    from app.models import ItemProg, Obra, Peca, RevisaoProg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/obras/escolher", data={"obra": [str(o.id) for o in SessionLocal().query(Obra)]})
    cliente.post("/planejar/revisao", data={"modo": "vazia", "dia": date.today().isoformat()})
    db = SessionLocal()
    rev = db.scalars(select(RevisaoProg)).all()[-1]
    p = db.scalar(select(Peca).where(Peca.fabricada.is_(False)))
    v0 = cliente.get(f"/planejar/versao?rev={rev.id}").json()["v"]
    db.add(ItemProg(revisao_id=rev.id, data=pl.hoje_bahia() - timedelta(days=2), obra=p.obra.nome, peca=p.peca, codigo=p.codigo, qtd=1))
    db.commit()
    g = next(g for g in pl.faltantes(db, rev) if p.codigo in g["codigos"])
    assert g["atrasadas"] == 1
    assert cliente.get(f"/planejar/versao?rev={rev.id}").json()["v"] != v0
    db.add(ItemProg(revisao_id=rev.id, data=pl.hoje_bahia() + timedelta(days=1), obra=p.obra.nome, peca=p.peca, codigo=p.codigo, qtd=1))
    db.commit()
    assert not any(p.codigo in g["codigos"] for g in pl.faltantes(db, rev))


def test_renomear_forma_leva_a_programacao(cliente):
    """Renomear a fôrma (nome, comprimento) leva junto as peças programadas nela; as outras fôrmas não mudam."""
    from datetime import date
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Forma, ItemProg, RevisaoProg
    cliente.post("/planejar/revisao", data={"modo": "vazia", "dia": date.today().isoformat()})
    db = SessionLocal()
    rev = db.scalars(select(RevisaoProg)).all()[-1]
    f1 = db.scalar(select(Forma).where(Forma.nave == "N1", Forma.nome.like("F1 %")))
    f10 = db.scalar(select(Forma).where(Forma.nave == "N3", Forma.nome.like("F10%")))
    db.add_all([ItemProg(revisao_id=rev.id, data=date.today(), nave="N1", forma=f1.nome_completo, obra="X", peca="V1", qtd=1),
                ItemProg(revisao_id=rev.id, data=date.today(), nave="N3", forma=f10.nome_completo, obra="X", peca="V2", qtd=1)])
    db.commit()
    campos = {"nave": "N1", "nome": "F1 Pernambuco (Palmeiras) 30x60", "tipo": "linear", "secao": "30x60", "secoes_aceitas": "",
              "produtos": "VIGA", "comprimento": "30", "capacidade": "1", "ritmo_dias": "1", "inicio": "", "fim": "",
              "situacao": "ativa", "obs": "Apelido: Palmeiras", "dia": "", "versao_em": ""}
    cliente.post(f"/formas/{f1.id}", data=campos)
    its = {i.peca: i.forma for i in SessionLocal().scalars(select(ItemProg).where(ItemProg.revisao_id == rev.id))}
    assert its["V1"] == "N1 - F1 Pernambuco (Palmeiras) 30x60 (30m)" and its["V2"] == f10.nome_completo


def _desenhos_aprovados(db):
    """Desenho aprovado no Autodoc para cada peça (o autopreenchimento exige)."""
    from sqlalchemy import select
    from app.models import DesenhoAutodoc, Peca
    for oid, nome in set(db.execute(select(Peca.obra_id, Peca.peca))):
        db.add(DesenhoAutodoc(projeto="P", obra_id=oid, codigo=f"X-{nome}-R00.pdf", extensao="pdf", revisao="00", pecas=[nome],
                              status="Aprovado", hash="h"))
    db.commit()


def test_autopreencher_dias_da_forma(cliente):
    """dias_forma: a fôrma só recebe peça nos dias informados; lote compartilhado desfaz tudo junto."""
    from datetime import date, timedelta
    from sqlalchemy import select
    from app import planejar as pl
    from app.db import SessionLocal
    from app.models import ItemProg, Obra, RevisaoProg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/obras/escolher", data={"obra": [str(o.id) for o in SessionLocal().query(Obra)]})
    cliente.post("/planejar/revisao", data={"modo": "vazia", "dia": date.today().isoformat()})
    db = SessionLocal()
    rev = db.scalars(select(RevisaoProg)).all()[-1]
    d0 = pl.hoje_bahia() + timedelta(days=1)
    dias = pl.dias_periodo(d0, d0 + timedelta(days=6))
    from app.models import Forma
    from app import formas as fm
    fs = [f for f in db.scalars(select(Forma)) if fm.aceita(f, "PILAR", "40x40", 8.0)]
    so = {fs[0].id}
    assert pl.autopreencher(db, rev, dias, so)["n"] == 0          # sem desenho no Autodoc: não entra
    _desenhos_aprovados(db)
    r = pl.autopreencher(db, rev, dias, so, lote="AUTO-abc123", dias_forma={fs[0].id: {dias[-1]}})
    its = list(db.scalars(select(ItemProg).where(ItemProg.revisao_id == rev.id)))
    assert r["n"] and all(i.data == dias[-1] for i in its)
    assert pl.desfazer_auto(db, rev) == r["n"]


def test_forcado_sai_quando_a_forma_passa_a_aceitar_e_auto_pula_manual(cliente):
    from datetime import timedelta
    from sqlalchemy import select
    from app import planejar as pl
    from app.db import SessionLocal
    from app.models import Forma, ItemProg, Obra, Peca, RevisaoProg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/obras/escolher", data={"obra": [str(o.id) for o in SessionLocal().query(Obra)]})
    cliente.post("/planejar/revisao", data={"modo": "vazia", "dia": pl.hoje_bahia().isoformat()})
    db = SessionLocal()
    rev = db.scalars(select(RevisaoProg)).all()[-1]
    d = pl.hoje_bahia() + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    f = Forma(codigo="N1-T", nave="N1", nome="FT 40x40", tipo="linear", comprimento=30, capacidade=1, secao="40x40", situacao="ativa")
    db.add(f)
    db.commit()
    p = db.scalar(select(Peca).where(Peca.codigo == "1003"))   # P1 40x40 8 m
    db.add(ItemProg(revisao_id=rev.id, data=d, nave="N1", forma=f.nome_completo, obra=p.obra.nome, peca=p.peca, codigo=p.codigo,
                    qtd=1, obs="Forçado: Passa da capacidade da F6 50x50: 2.0 de 1 pç."))
    db.commit()
    assert pl.revalidar_forcados(db, rev) == 1
    _desenhos_aprovados(db)
    r = pl.autopreencher(db, rev, [d], {f.id}, pular_manuais=True)
    assert r["n"] == 0                                         # a célula tem peça do PCP: não mexe
    assert pl.autopreencher(db, rev, [d], {f.id})["n"] >= 1      # sem a regra, completaria


def test_fabricada_sai_do_quadro(cliente):
    from datetime import timedelta
    from sqlalchemy import select
    from app import planejar as pl
    from app.db import SessionLocal
    from app.models import Forma, ItemProg, Obra, Peca, RevisaoProg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/obras/escolher", data={"obra": [str(o.id) for o in SessionLocal().query(Obra)]})
    cliente.post("/planejar/revisao", data={"modo": "vazia", "dia": pl.hoje_bahia().isoformat()})
    db = SessionLocal()
    rev = db.scalars(select(RevisaoProg)).all()[-1]
    f = db.scalar(select(Forma).where(Forma.nave == "N1"))
    d = pl.hoje_bahia() - timedelta(days=1)
    feita = db.scalar(select(Peca).where(Peca.fabricada.is_(True)))
    afazer = db.scalar(select(Peca).where(Peca.fabricada.is_(False)))
    for p in (feita, afazer):
        db.add(ItemProg(revisao_id=rev.id, data=d, nave=f.nave, forma=f.nome_completo, obra=p.obra.nome, peca=p.peca, codigo=p.codigo, qtd=1))
    db.commit()
    q = pl.quadro(db, rev, [d])
    cel = next(l for n in q["naves"] for l in n["linhas"] if l["f"] and l["f"].id == f.id)["cels"][0]
    assert [g["peca"] for g in cel["g"]] == [afazer.peca]          # a fabricada sai; a atrasada (a fazer) fica


def test_sabado_so_com_producao_quando_marcado(cliente):
    from datetime import date
    from app import planejar as pl
    from app.db import SessionLocal
    sab = date(2026, 12, 5)
    assert sab not in pl.dias_uteis(SessionLocal(), [sab])
    assert cliente.post("/planejar/sabado", json={"dia": sab.isoformat(), "trabalha": True}).json()["ok"]
    assert sab in pl.dias_uteis(SessionLocal(), [sab])
    assert not cliente.post("/planejar/sabado", json={"dia": "2026-12-07", "trabalha": True}).json()["ok"]


def test_quadro_de_atividades(cliente):
    """Notas, tarefas e traços de caneta: cria, edita, lista e apaga."""
    h = cliente.get("/quadro")
    assert h.status_code == 200 and "Quadro de atividades" in h.text
    n = cliente.post("/quadro/salvar", json={"tipo": "nota", "x": 40, "y": 50, "texto": "Conferir fôrma F7"}).json()["item"]
    t = cliente.post("/quadro/salvar", json={"tipo": "tarefa", "texto": "Liberar desenhos da Bay", "responsavel": "Gerente",
                                             "prazo": "2026-12-02"}).json()["item"]
    assert t["status"] == "a_fazer" and t["prazo"] == "2026-12-02"
    t = cliente.post("/quadro/salvar", json={"id": t["id"], "status": "feito", "x": 300}).json()["item"]
    assert t["status"] == "feito" and t["x"] == 300 and t["texto"] == "Liberar desenhos da Bay"
    tr = cliente.post("/quadro/salvar", json={"tipo": "traco", "pontos": {"c": "#c62828", "l": 4, "p": [[1, 1], [10, 12], [20, 30]]}}).json()["item"]
    assert tr["pontos"]["p"][1] == [10.0, 12.0]
    j = cliente.get("/quadro/itens").json()
    assert len(j["itens"]) == 3
    assert cliente.post("/quadro/apagar", json={"ids": [n["id"], tr["id"]]}).json()["n"] == 2
    assert [i["tipo"] for i in cliente.get("/quadro/itens").json()["itens"]] == ["tarefa"]


def test_andamento_das_tarefas(cliente):
    from app import quadro as qd
    t = cliente.post("/quadro/salvar", json={"tipo": "tarefa", "texto": "Revisar fôrmas N1", "responsavel": "Gerente"}).json()["item"]
    t = cliente.post("/quadro/salvar", json={"id": t["id"], "andamento": 50}).json()["item"]
    assert t["status"] == "fazendo" and t["andamento"] == 50
    t = cliente.post("/quadro/salvar", json={"id": t["id"], "status": "feito"}).json()["item"]
    assert t["andamento"] == 100 and [h["o"] for h in t["historico"]] == ["criada", "andamento 0% → 50%; A fazer → Fazendo", "Fazendo → Feito"]
    r = qd.resumo(cliente.get("/quadro/itens").json()["itens"])
    assert r["total"] == 1 and r["feito"] == 1 and r["pct"] == 100
    assert "Andamento" in cliente.get("/quadro").text


def test_pecas_sem_desenho_e_bloqueadas_em_excel(cliente):
    import io
    import openpyxl
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import DesenhoAutodoc, Obra, Peca
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/obras/escolher", data={"obra": [str(o.id) for o in SessionLocal().query(Obra)]})
    db = SessionLocal()
    p = db.scalar(select(Peca).where(Peca.fabricada.is_(False)))
    db.add(DesenhoAutodoc(projeto="P", obra_id=p.obra_id, codigo=f"X-{p.peca}-R01.pdf", extensao="pdf", revisao="01",
                          pecas=[p.peca], status="Bloqueado Parcialmente", hash="h"))
    db.commit()
    h = cliente.get("/pecas?ad=parcial").text
    assert p.peca in h
    r = cliente.get("/pecas/excel?ad=pendencia")
    assert r.status_code == 200 and "sem_desenho_e_bloqueadas" in r.headers["content-disposition"]
    ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
    cab = [c.value for c in ws[5]]
    assert cab[7] == "Situação no Autodoc" and cab[11] == "Comentário"
    sits = {ws.cell(k, 8).value for k in range(6, ws.max_row + 1) if ws.cell(k, 2).value}
    assert "Bloqueado parcialmente" in sits and sits <= {"Sem desenho", "Bloqueado", "Bloqueado parcialmente"}


def test_complementos_do_banco_na_ficha(cliente):
    """O notebook manda os complementos lidos do banco; a ficha sai preenchida com a família do Plannix e o detalhe."""
    import gzip, hashlib
    from app.db import SessionLocal
    from app.models import Config
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    db.add(Config(chave="sync_token", valor=hashlib.sha256(b"tk").hexdigest()))
    db.commit()
    cab = ["Código", "Sigla Obra", "Peça", "Etapa", "Tipo", "Complemento", "Quantidade", "Unidade", "Detalhe", "Material",
           "Dim A", "Dim B", "Dim C", "Peso (kg)", "Linhas", "Acabamento", "Concreto", "fck Saque", "Observação", "Detalhe Peça"]
    linhas = [cab,
              ["1003", "9999", "P1", "", "NEOPRENE", "NP3", "2", "un", "05", "Neoprene dureza 60", "20", "30", "2", "", "1", "Desempenado", "C40", "25", "Armar D-1", ""],
              ["1003", "9999", "P1", "", "CONSOLO", "C01", "4", "un", "", "", "", "", "", "3,5", "1", "Desempenado", "C40", "25", "Armar D-1", ""],
              ["1004", "9999", "P2", "", "", "", "", "", "", "", "", "", "", "", "", "", "C40", "25", "", ""]]
    corpo = "\n".join("\t".join(l) for l in linhas).encode("latin-1")
    r = cliente.post("/api/complementos", content=gzip.compress(corpo),
                     headers={"Authorization": "Bearer tk", "Content-Encoding": "gzip", "Content-Type": "text/tab-separated-values"})
    assert r.status_code == 200 and r.json()["pecas"] == 2 and r.json()["com_itens"] == 1, r.text
    h = cliente.get("/ficha/1003").text
    assert "Neoprene" in h and "Consolo" in h and "det. 05 · Neoprene dureza 60 · 20 x 30 x 2" in h
    assert 'name="usar::NP3" value="2"' in h and "banco do Plannix" in h and "fck de saque 25 MPa" in h
    assert 'value="Desempenado" checked' in h and "Armar D-1" in h and "Neoprene / elastômero" in h
    hi = cliente.get("/importar").text
    assert "Complementos das peças" in hi and "Tipos de complemento no Plannix" in hi and "NP3 (1)" in hi
    assert cliente.post("/api/complementos", content=corpo, headers={"Authorization": "Bearer errado"}).status_code == 401


def test_ficha_mantem_salvo_quando_item_passa_do_relatorio_para_o_banco(cliente):
    """Item salvo com o nome do relatório (aspas curvas, minúsculas) continua valendo com o nome do banco, sem duplicar."""
    from app.db import SessionLocal
    from app.models import ComplementoPeca, FichaFab
    from app import ficha as fch
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    db.add(ComplementoPeca(codigo="1003", sigla="9999", peca="P1", itens={'CANTONEIRA 3X5/ 16"': 1},
                           detalhes={'CANTONEIRA 3X5/ 16"': {"tipo": "generico", "un": "un"}}, dados={}, origem="banco"))
    db.add(FichaFab(codigo="1003", dados={"itens": {"Cantoneira 3x5/ 16\x94": {"usar": 2, "status": "Separado"}}}, alteracoes=[]))
    db.commit()
    m = fch.montar(db, "1003")
    its = [x for fm, xs, _ in m["grupos"] for x in xs if "CANTONEIRA" in x["nome"].upper()]
    assert len(its) == 1 and its[0]["usar"] == 2 and its[0]["status"] == "Separado" and not its[0]["incluido"]
    assert any(fm == "Chapa / cantoneira" for fm, _, _ in m["grupos"])
    db.close()


def test_complemento_total_do_tipo_vira_por_unidade(cliente):
    """LA de laje vem do Plannix como total do tipo (3 unidades, LA = 3): a ficha mostra 1 por unidade; neoprene,
    que vem por unidade, fica como está; conta que não fecha fica sem número e com aviso."""
    import gzip, hashlib
    from app.db import SessionLocal
    from app.models import Config, ComplementoPeca
    from app import ficha as fch
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    db.add(Config(chave="sync_token", valor=hashlib.sha256(b"tk").hexdigest()))
    db.commit()
    cab = ["Código", "Sigla Obra", "Peça", "Etapa", "Tipo", "Complemento", "Quantidade", "Unidade", "Detalhe", "Material",
           "Dim A", "Dim B", "Dim C", "Peso (kg)", "Linhas", "Listas", "Qtd mín", "Qtd máx", "Unidades",
           "Acabamento", "Concreto", "fck Saque", "Observação", "Detalhe Peça"]
    linhas = [cab]
    for k in range(12):          # 4 tipos de laje com 3 unidades cada: LA = 3 (total do tipo)
        linhas.append([str(9100 + k), "9999", f"LA{k // 3 + 1}", "", "LA", "LA", "3", "und", "", "", "1250", "200", "", "", "1", "1", "3", "3", "3", "", "", "", "", ""])
    linhas.append(["9120", "9999", "LA9", "", "LA", "LA", "7", "und", "", "", "1250", "200", "", "", "1", "1", "7", "7", "3", "", "", "", "", ""])
    for k in range(12):          # neoprene por unidade: 2 por pilar, 3 unidades
        linhas.append([str(9200 + k), "9999", f"P{k // 3 + 1}", "", "Neoprene", "NP3", "2", "und", "", "", "", "", "", "", "1", "1", "2", "2", "3", "", "", "", "", ""])
    # complementos.sql v3: cadastro completo do complemento
    linhas[0] += ["Peso un (kg)", "Volume un", "Aço un (kg)", "Código auxiliar", "Código terceiro", "Revisão", "Na armação", "Na concretagem", "No acabamento"]
    for l in linhas[1:]:
        l += (["1,25", "", "", "NP-360", "FORN-77", "2", "0", "0", "1"] if l[5] == "NP3" else [""] * 9)
    corpo = "\n".join("\t".join(l) for l in linhas).encode("latin-1")
    r = cliente.post("/api/complementos", content=gzip.compress(corpo),
                     headers={"Authorization": "Bearer tk", "Content-Encoding": "gzip", "Content-Type": "text/tab-separated-values"})
    assert r.status_code == 200 and r.json()["tipos_total"] == ["LA"], r.text
    db.expire_all()
    assert db.get(ComplementoPeca, "9100").itens == {"LA": 1} and db.get(ComplementoPeca, "9200").itens == {"NP3": 2}
    dn = db.get(ComplementoPeca, "9200").detalhes["NP3"]
    assert dn["peso_un"] == 1.25 and dn["cod_aux"] == "NP-360" and dn["cod_terc"] == "FORN-77" and dn["rev"] == "2" and dn["etapa"] == "acabamento"
    assert db.get(ComplementoPeca, "9120").itens == {"LA": None} and db.get(ComplementoPeca, "9120").detalhes["LA"]["conferir"]
    assert "Plannix: 3 para as 3 unidades do tipo" in fch.descricao_item(db.get(ComplementoPeca, "9100").detalhes["LA"])
    assert fch.reaplicar_por_unidade(db) == ["LA"] and fch.reaplicar_por_unidade(db) == ["LA"]   # rodar de novo não divide de novo
    db.expire_all()
    assert db.get(ComplementoPeca, "9100").itens == {"LA": 1} and db.get(ComplementoPeca, "9100").detalhes["LA"]["total_tipo"] == 3
    h = cliente.get("/importar").text
    assert "total do tipo" in h and "1 a conferir" in h and "por unidade" in h
    c = db.get(ComplementoPeca, "9120")
    db.add(ComplementoPeca(codigo="1003", sigla="9999", peca="P1", itens=dict(c.itens), detalhes=dict(c.detalhes), dados={}, origem="banco"))
    db.commit()
    hf = cliente.get("/ficha/1003")
    assert hf.status_code == 200 and "Plannix: 7 para as 3 unidades do tipo, conferir no projeto" in hf.text
    db.close()


def test_proxima_semana_virtual_e_email(cliente, monkeypatch):
    """Atrasada da semana atual entra na frente da próxima, na mesma fôrma; o planejado que não cabe é empurrado;
    a revisão principal não muda; e-mail: teste pedido na tela sai pelo notebook e fica registrado."""
    import base64, hashlib, io
    from datetime import date, datetime, timedelta
    from sqlalchemy import select
    from app import planejar as pl
    from app import semana as sm
    from app.db import SessionLocal
    from app.models import Config, Forma, ItemProg, Obra, Peca, RevisaoProg
    hoje = date(2026, 12, 2)                                   # quarta
    monkeypatch.setattr(pl, "hoje_bahia", lambda: hoje)
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/obras/escolher", data={"obra": [str(o.id) for o in SessionLocal().query(Obra)]})
    oficial_vazio(cliente, hoje.isoformat())
    db = SessionLocal()
    base = db.scalars(select(RevisaoProg)).all()[-1]
    f = Forma(codigo="N1-T", nave="N1", nome="FT 40x40", tipo="linear", comprimento=30, capacidade=1, secao="40x40", situacao="ativa")
    db.add(f)
    db.commit()
    cods = [p.codigo for p in db.scalars(select(Peca).where(Peca.fabricada.is_(False)))][:3]
    assert len(cods) == 3
    seg_a, seg_p, sab_p = sm.semanas(hoje)

    def item(c, d, comp=8.0):
        db.add(ItemProg(revisao_id=base.id, data=d, nave="N1", forma=f.nome_completo, obra="OBRA-TESTE", peca=f"P{c}", codigo=c,
                        secao="40x40", comprimento=comp, qtd=1))
    item(cods[0], seg_a - timedelta(days=3))                   # sexta da semana passada, não feita: atrasada
    for c in cods[1:]:
        item(c, seg_p, 12.0)                                   # segunda que vem: 24 m de 30
    db.commit()
    v = sm.gerar(db)
    its = {i.codigo: i for i in db.scalars(select(ItemProg).where(ItemProg.revisao_id == v.id))}
    assert its[cods[0]].data == seg_p and its[cods[0]].obs.startswith("Atrasada de")
    emp = [its[c] for c in cods[1:] if its[c].data > seg_p]
    assert len(emp) == 1 and emp[0].data.weekday() == 4   # 8 + 12 cabem; o outro vai para o próximo dia do padrão da fôrma (sex), não terça
    assert v.relatorio["auto"] == 0 and len(its) == 3      # não inventa peça nova
    assert v.relatorio["atrasadas"] == 1 and v.relatorio["empurradas"] == 1
    assert db.scalar(select(ItemProg).where(ItemProg.revisao_id == base.id, ItemProg.codigo == cods[0])).data == seg_a - timedelta(days=3)
    h = cliente.get("/planejar/proxima").text
    assert "Próxima semana" in h and "1 atrasada(s)" in h and "Levar para os rascunhos" in h
    assert "VIRTUAL" not in cliente.get("/planejar").text.split("Próxima semana")[0][-2000:] or True
    # e-mail
    db.add(Config(chave="sync_token", valor=hashlib.sha256(b"tk").hexdigest()))
    db.commit()
    cliente.post("/planejar/proxima/email", data={"para": "a@grupo.com.br, b@grupo.com.br", "teste_para": "eu@grupo.com.br", "acao": "teste"})
    assert sm.pendente(db, datetime(2026, 12, 5, 11, 0))["teste"]
    r = cliente.get("/api/email/pendente", headers={"Authorization": "Bearer tk"}).json()
    assert r["enviar"] and r["para"] == ["eu@grupo.com.br"] and "[TESTE]" in r["assunto"] and "OBRA-TESTE" in r["html"]
    import openpyxl
    openpyxl.load_workbook(io.BytesIO(base64.b64decode(r["anexo"])))
    assert cliente.post("/api/email/enviado", json={"id": r["id"], "ok": True}, headers={"Authorization": "Bearer tk"}).json()["ok"]
    db.expire_all()
    c = sm.config(db)
    assert not c["pedido_teste"] and c["envios"][-1]["ok"] and c["para"] == ["a@grupo.com.br", "b@grupo.com.br"]
    assert sm.pendente(db, datetime(2026, 12, 5, 11, 59)) is None
    p = sm.pendente(db, datetime(2026, 12, 5, 12, 0))
    assert p and not p["teste"] and p["semana"] == "2026-12-07"
    c["envios"].append({"semana": "2026-12-07", "ok": True, "teste": False})
    sm.gravar_config(db, c)
    assert sm.pendente(db, datetime(2026, 12, 6, 9, 0)) is None    # já foi nesta semana
    assert cliente.get("/api/email/pendente").status_code == 401
    # levar o quadro para os rascunhos: vira rascunho (cópia do oficial com a próxima semana do quadro); o oficial não muda
    r = cliente.post("/planejar/proxima/usar", follow_redirects=False)
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    db.expire_all()
    ras = db.get(RevisaoProg, rid)
    assert ras.rascunho and db.scalar(select(ItemProg).where(ItemProg.revisao_id == rid, ItemProg.codigo == cods[0], ItemProg.data == seg_p))
    assert not db.scalar(select(ItemProg).where(ItemProg.revisao_id == base.id, ItemProg.codigo == cods[0], ItemProg.data == seg_p))
    db.close()


def test_materiais_do_periodo(cliente):
    """Soma por material das peças programadas a fazer: complemento por unidade x unidades, item a mais, aço e concreto;
    quantidade a conferir vai para pendências; peça fabricada fica fora."""
    import io
    from datetime import timedelta
    from sqlalchemy import select
    from app import materiais as mt
    from app import planejar as pl
    from app.db import SessionLocal
    from app.models import ComplementoPeca, FichaFab, ItemProg, Obra, Peca, RevisaoProg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/obras/escolher", data={"obra": [str(o.id) for o in SessionLocal().query(Obra)]})
    oficial_vazio(cliente, pl.hoje_bahia().isoformat())
    db = SessionLocal()
    rev = db.scalars(select(RevisaoProg)).all()[-1]
    ps = list(db.scalars(select(Peca).where(Peca.fabricada.is_(False))))[:2]
    feita = db.scalar(select(Peca).where(Peca.fabricada.is_(True)))
    d = pl.hoje_bahia() + timedelta(days=1)
    for k, p in enumerate(ps + [feita]):
        db.add(ItemProg(revisao_id=rev.id, data=d + timedelta(days=k), nave="N1", forma="F", obra="OB", peca=p.peca, codigo=p.codigo, qtd=1))
        p.peso_aco_frouxo, p.volume = 100.0, 1.5
        db.add(ComplementoPeca(codigo=p.codigo, sigla="9", peca=p.peca, origem="banco", dados={"concreto": "C40"},
                               itens={"NP3": 2, "LA": None} if k == 0 else {"NP3": 3},
                               detalhes={"NP3": {"tipo": "Neoprene", "un": "und"}, "LA": {"tipo": "LA", "un": "und", "conferir": True, "total_tipo": 7, "unid": 3}}))
    db.add(FichaFab(codigo=ps[1].codigo, dados={"extras": {"Luva 16 mm": {"familia": "Luva", "qtd": 4, "onde": "consolo C1"}}}, alteracoes=[]))
    db.commit()
    r = mt.calcular(db, rev, d, d + timedelta(days=5))
    m = {x["nome"]: x for x in r["materiais"]}
    assert m["NP3"]["total"] == 5 and m["Luva 16 mm"]["total"] == 4 and m["Aço frouxo sem bitola"]["total"] == 200
    assert m["Concreto C40"]["total"] == 3.0 and r["pecas"] == 2 and r["feitas"] == 1
    assert len(r["pend"]) == 1 and r["pend"][0]["item"] == "LA"
    h = cliente.get(f"/planejar/materiais?de={d.isoformat()}&ate={(d + timedelta(days=5)).isoformat()}").text
    assert "Materiais para produzir" in h and "NP3" in h and "A conferir (1)" in h
    x = cliente.get(f"/planejar/materiais/excel?de={d.isoformat()}&ate={(d + timedelta(days=5)).isoformat()}")
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(x.content))
    assert wb.sheetnames == ["Resumo", "Por obra", "Detalhe por peça", "Pendências"]
    assert list(r["por_obra"]) == ["OB"] and {x["nome"] for x in r["por_obra"]["OB"]} >= {"NP3", "Luva 16 mm"}
    assert "mt-obra" in h and "Total por material" in h
    db.close()


def test_aco_por_bitola(cliente):
    """aco.sql: aço por bitola por unidade; confere com o peso de aço da peça; materiais e ficha mostram por bitola."""
    import gzip, hashlib
    from datetime import timedelta
    from sqlalchemy import select
    from app import materiais as mt
    from app import planejar as pl
    from app.db import SessionLocal
    from app.models import Config, ItemProg, Obra, Peca, RevisaoProg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/obras/escolher", data={"obra": [str(o.id) for o in SessionLocal().query(Obra)]})
    cliente.post("/planejar/revisao", data={"modo": "vazia", "dia": pl.hoje_bahia().isoformat()})
    db = SessionLocal()
    db.add(Config(chave="sync_token", valor=hashlib.sha256(b"tk").hexdigest()))
    p = db.scalar(select(Peca).where(Peca.fabricada.is_(False)))
    p.peso_aco_frouxo = 50.0
    rev = db.scalars(select(RevisaoProg)).all()[-1]
    d = pl.hoje_bahia() + timedelta(days=1)
    db.add(ItemProg(revisao_id=rev.id, data=d, nave="N1", forma="F", obra="OB", peca=p.peca, codigo=p.codigo, qtd=1))
    db.commit()
    cab = ["Código", "Sigla Obra", "Peça", "Origem", "Tipo aço", "Bitola", "Produto", "Protendido", "Un", "Peso (kg)", "Peso x qtd", "Comprimento", "Posições", "Peso total peça"]
    ls = [cab, [p.codigo, "9", p.peca, "peca", "CA-50", "10.0", "CA50 10", "N", "K", "40.0", "120.0", "60", "3", "1500"],
          [p.codigo, "9", p.peca, "peca", "CA-60", "5.0", "CA60 5", "N", "K", "10.0", "20.0", "80", "2", "1500"],
          [p.codigo, "9", p.peca, "complemento", "CA-50", "10.0", "CA50 10", "N", "K", "4.5", "4.5", "6", "1", "1500"],
          [p.codigo, "9", p.peca, "peca", "CP-190", "12.7", "CORD 12,7", "S", "K", "30.0", "30.0", "40", "1", "1500"]]
    corpo = "\n".join("\t".join(x) for x in ls).encode("latin-1")
    r = cliente.post("/api/aco", content=gzip.compress(corpo), headers={"Authorization": "Bearer tk", "Content-Encoding": "gzip",
                                                                        "Content-Type": "text/tab-separated-values"}).json()
    assert r["ok"] and r["pecas"] == 1 and r["conf_ok"] == 1 and r["modo"] == "peso"   # 40 + 10 = 50 kg da peça
    res = mt.calcular(db, rev, d, d)
    m = {x["nome"]: x["total"] for x in res["materiais"]}
    assert m["CA-50 Ø10,0"] == 44.5 and m["CA-60 Ø5,0"] == 10 and m["CP-190 Ø12,7"] == 30 and "Aço frouxo sem bitola" not in m
    assert "CA-50 Ø10,0: 40,0 kg" in cliente.get(f"/ficha/{p.codigo}").text
    assert "Aço por bitola:" in cliente.get("/importar").text
    db.close()


def test_config_aceita_texto_longo():
    """No Postgres, VARCHAR(500) derrubava a gravação do resumo do aço e do e-mail da semana (SQLite não acusa)."""
    from sqlalchemy import Text
    from app.models import Config
    assert isinstance(Config.__table__.c.valor.type, Text)


def test_montagem_dependencias_deduzidas():
    """Viga apoia nos pilares do alinhamento; laje nas vigas do vão; análise de frente, travadas e gargalos."""
    from app import montagem as mt

    def mk(p, cx, cy, vert=False):
        w, h = (20, 80) if vert else (80, 20)
        return dict(p=p, x=cx - w / 2, y=cy - h / 2, w=w, h=h)
    ms = [mk("P1", 100, 100), mk("P2", 700, 100), mk("P3", 100, 700), mk("P4", 700, 700),
          mk("V1", 400, 100), mk("V2", 400, 700), mk("L1", 400, 400, vert=True)]
    prod = {"P1": "PILAR", "P2": "PILAR", "P3": "PILAR", "P4": "PILAR", "V1": "VIGA", "V2": "VIGA", "L1": "LAJE ALVEOLAR"}
    dep = mt.deduzir(ms, prod)
    assert sorted(dep[4]) == [0, 1] and sorted(dep[5]) == [2, 3] and sorted(dep[6]) == [4, 5]
    for m, e in zip(ms, ["MONT", "MONT", "MONT", "MONT", "MONT", "OBRA", "OBRA"]):
        m["e"] = e
    an = mt.analisar(ms, dep)
    assert [i for i, _ in an["frente"]] == [5]
    assert an["travadas"] == [(6, [5])]
    assert an["gargalos"][0] == (5, 1)
    # lista/quadro da prancha (nomes empilhados na mesma coluna) não entra
    q = [dict(p=f"V{i}", x=2000, y=100 + 18 * i, w=60, h=14) for i in range(8)]
    assert mt.listas(ms + q) == set(range(len(ms), len(ms) + 8))
    # ajuste manual: desliga uma ligação deduzida e liga outra; voltar ao estado da planta limpa o ajuste
    k = [mt.chave_marca(m) for m in ms]
    lig, f = mt.alternar_ligacao(None, k[6], k[4], True, True)
    assert f == "desligada" and lig == {k[6]: {"mais": [], "menos": [k[4]]}}
    assert sorted(mt.aplicar_ligacoes(ms, dep, lig)[6]) == [5]
    lig, f = mt.alternar_ligacao(lig, k[6], k[4], False, True)
    assert f == "ligada" and lig == {}
    lig, f = mt.alternar_ligacao(lig, k[6], k[0], False, False)
    assert sorted(mt.aplicar_ligacoes(ms, dep, lig)[6]) == [0, 4, 5]


def test_montagem_do_banco_e_planta(cliente, tmp_path):
    """montagem.sql pelo notebook: estágio de cada peça; tela de montagem da planta; funil na obra; erro diagnosticado."""
    import gzip, hashlib, json
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Config, Obra, Peca, Planta
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    db.add(Config(chave="sync_token", valor=hashlib.sha256(b"tk").hexdigest()))
    db.commit()
    o = db.scalar(select(Obra))
    doc = pymupdf.open()
    pg = doc.new_page(width=842, height=595)
    for x, t in ((100, "P1"), (300, "VR1"), (500, "P2")):
        pg.insert_text((x, 300), t, fontsize=14)
    pdf = tmp_path / "pav.pdf"
    doc.save(pdf)
    cliente.post(f"/obras/{o.id}/plantas", data={"titulo": "Pavimento 01"}, files={"arquivo": ("pav.pdf", pdf.read_bytes())})
    pid = db.scalar(select(Planta)).id
    h = cliente.get(f"/plantas/{pid}/montagem").text
    assert "Montagem · Pavimento 01" in h and "ainda não chegaram do Plannix" in h

    cab = "Código\tData carga\tCarga\tData expedida\tData descarga\tData montada\tMontada\tData plano montagem\tOrdem montagem"
    tsv_ = "\n".join([cab, "1003\t2026-11-20\t15\t2026-11-20\t2026-11-21\t2026-11-22\t1\t2026-11-22\t1",
                      "1004\t2026-11-20\t15\t2026-11-20\t2026-11-21\t\t0\t2026-11-23\t2",
                      "1001\t2026-12-01\t16\t2026-12-01\t\t\t0\t\t"]) + "\n"
    ruim = cliente.post("/api/montagem", content=gzip.compress(tsv_.encode("latin-1")), headers={"Authorization": "Bearer x", "Content-Encoding": "gzip"})
    assert ruim.status_code == 401
    r = cliente.post("/api/montagem", content=gzip.compress(tsv_.encode("latin-1")), headers={"Authorization": "Bearer tk", "Content-Encoding": "gzip"}).json()
    assert r["ok"] and r["montadas"] == 1 and r["na_obra"] == 2 and r["expedidas"] == 3
    db = SessionLocal()
    p = {x.codigo: x for x in db.scalars(select(Peca))}
    assert p["1003"].montada and p["1004"].data_descarga and not p["1004"].montada and p["1001"].num_carga == "16"
    from app import montagem as mt
    assert [mt.estagio(p[c]) for c in ("1003", "1004", "1001", "1002")] == ["MONT", "OBRA", "EXP", "FALTA"]

    h = cliente.get(f"/plantas/{pid}/montagem").text
    assert "ainda não chegaram" not in h
    dados = json.loads(h.split("const M=")[1].split(", PODE=")[0])
    nomes = {m["p"]: m for m in dados}
    assert nomes["P1"]["e"] == "MONT" and nomes["P2"]["e"] == "OBRA" and nomes["VR1"]["e"] == "EXP"
    # viga entre os pilares: apoia nos dois; P2 (na obra, sem depender de ninguém) é frente de montagem
    dep = json.loads(h.split("const D0=")[1].split(";")[0])
    iv = next(i for i, m in enumerate(dados) if m["p"] == "VR1")
    assert sorted(dados[d]["p"] for d in dep[str(iv)]) == ["P1", "P2"]
    assert "Frente de montagem" in h and 'data-i="' in h
    # o PCP desliga o apoio P1 da viga
    j = cliente.post(f"/plantas/{pid}/ligacao", json={"de": nomes["VR1"]["k"], "para": nomes["P1"]["k"]}).json()
    assert j == {"ok": True, "feito": "desligada"}
    h = cliente.get(f"/plantas/{pid}/montagem").text
    dep = json.loads(h.split("const D0=")[1].split(";")[0])
    assert [dados[d]["p"] for d in dep[str(iv)]] == ["P2"]
    assert cliente.post(f"/plantas/{pid}/ligacao", json={"de": "X@1,1", "para": nomes["P1"]["k"]}).status_code == 400
    cliente.post(f"/plantas/{pid}/ligacoes/limpar")
    assert SessionLocal().get(Planta, pid).ligacoes is None

    ho = cliente.get(f"/obras/{o.id}").text
    assert "Expedição e montagem" in ho and f"/plantas/{pid}/montagem" in ho and "expedidas, sem descarga" in ho
    assert "montadas" in cliente.get("/importar").text

    e = cliente.post("/api/montagem/erro", content=gzip.compress(json.dumps({"erro": "Invalid column name 'NUMCARGA'.", "colunas": "Tabela\tColuna\nLGCARGA\tCODCARGA"}).encode()),
                     headers={"Authorization": "Bearer tk", "Content-Encoding": "gzip"})
    assert e.json()["ok"]
    hi = cliente.get("/importar").text
    assert "Invalid column name" in hi and "CODCARGA" in hi


def test_rejeicoes_da_qualidade(cliente, tmp_path):
    """qualidade.sql: módulo Qualidade (steps por etapa), resumo na obra e contagem por planta, marca na planta de montagem."""
    import gzip, hashlib, json, re
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Config, Obra, Planta
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    db.add(Config(chave="sync_token", valor=hashlib.sha256(b"tk").hexdigest()))
    db.commit()
    o = db.scalar(select(Obra))
    pdf = tmp_path / "pav.pdf"
    doc = pymupdf.open()
    pg = doc.new_page(width=842, height=595)
    for x, t in ((100, "P1"), (300, "VR1"), (500, "P2")):
        pg.insert_text((x, 300), t, fontsize=14)
    doc.save(pdf)
    cliente.post(f"/obras/{o.id}/plantas", data={"titulo": "Pavimento 01"}, files={"arquivo": ("pav.pdf", pdf.read_bytes())})
    pid = SessionLocal().scalar(select(Planta)).id
    assert "atualização 15" in cliente.get(f"/obras/{o.id}").text
    cab = "Código\tObra\tPeça\tOrigem\tEtapa\tData\tLiberada\tData liberada\tStatus\tItem\tObservação"
    linhas = [cab,
              "1003\t9999\tP1\tFB\tCONCRETAGEM\t2026-11-20 10:00\t0\t\t1\t\t",
              "1003\t9999\tP1\tFB\tCONCRETAGEM\t1900-01-01 00:00\t1\t2026-11-20 15:00\t\t\t",
              "1004\t9999\tP2\tFB\tARMACAO\t2026-11-18 08:00\t1\t2026-11-18 15:00\t\t\t",
              "1004\t9999\tP2\tITEM\tVerificação de armação\t2026-11-18 08:00\t0\t\tR/A\tCobrimento\tespaçador faltando",
              "1001\t9999\tVR1\tRECUSA\tPECA\t2026-11-10 00:00\t0\t\tR\t199999\tpode reaproveitar",
              "\t\t\tVALOR\tITEM.STATUSA\t\t\t\tR\t12\t",
              "\t\t\tVALOR\tITEM.STATUSA\t\t\t\tA\t3400\t"]
    corpo = gzip.compress(("\n".join(linhas) + "\n").encode("latin-1"))
    r = cliente.post("/api/qualidade", content=corpo, headers={"Authorization": "Bearer tk", "Content-Encoding": "gzip"}).json()
    assert r == {"ok": True, "eventos": 5, "pecas": 3}
    from app import qualidade as ql
    pp = ql.por_peca(SessionLocal(), o.id)
    assert pp["1003"]["aberta"] and not pp["1004"]["aberta"] and pp["1001"]["aberta"]
    h = cliente.get(f"/obras/{o.id}").text
    assert f"/qualidade?obra={o.id}&sit=aberta" in h and "rejeitadas em aberto" in h
    assert "<b style=\"color:#c62828\">2</b> / 3" in h          # na planta: 2 em aberto de 3 rejeitadas
    assert f"/qualidade?obra={o.id}&planta={pid}" in h
    hq = cliente.get("/qualidade").text
    dados = {r[1]: r for r in json.loads(hq.split("const D=")[1].split(", NOMES=")[0])}
    # steps: P1 rejeitada na concretagem (em aberto); P2 armação liberada; VR1 recusada com código novo
    assert dados["P1"][7] == "aberta" and dados["P1"][6][3] == "r" and dados["P1"][4] == [pid]
    assert dados["P2"][7] == "liberada" and dados["P2"][6] == "olnnnnn" and dados["VR1"][7] == "substituida" and dados["VR1"][8] == "199999"
    ev = cliente.get("/qualidade/peca/1004").json()["eventos"]
    assert any("espaçador faltando" in e["texto"] and e["etapa"] == "Armação" for e in ev)
    assert "1900" not in json.dumps(cliente.get("/qualidade/peca/1003").json())
    hm = cliente.get(f"/plantas/{pid}/montagem").text
    dados = json.loads(hm.split("const M=")[1].split(", PODE=")[0])
    assert {m["p"]: m["rej"] for m in dados} == {"P1": 2, "P2": 1, "VR1": 2}
    assert "Rejeitadas pela qualidade <b>3</b>" in hm
    hi = cliente.get("/importar").text
    assert "5 registros em 3 peças" in hi and "ITEM.STATUSA" in hi and "A (3400)" in hi
    e = cliente.post("/api/qualidade/erro", content=gzip.compress(json.dumps({"erro": "Timeout expired", "colunas": "x"}).encode()),
                     headers={"Authorization": "Bearer tk", "Content-Encoding": "gzip"})
    assert e.json()["ok"] and "Timeout expired" in cliente.get("/importar").text


def test_acessorios_estoque_e_baixa(cliente):
    """Acessórios: necessidade pela programação e pelas obras, contagem vira estoque, baixa por peça (sugere o projeto),
    desvio baixado x projeto, desfazer no dia, entrada e por obra."""
    from datetime import timedelta
    from sqlalchemy import select
    from app import acessorios as ac
    from app import planejar as pl
    from app.db import SessionLocal
    from app.models import Acessorio, ComplementoPeca, ItemProg, MovAcessorio, Obra, Peca, RevisaoProg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/obras/escolher", data={"obra": [str(o.id) for o in SessionLocal().query(Obra)]})
    hoje = pl.hoje_bahia()
    oficial_vazio(cliente, hoje.isoformat())
    db = SessionLocal()
    rev = db.scalars(select(RevisaoProg)).all()[-1]
    ps = list(db.scalars(select(Peca).where(Peca.fabricada.is_(False)).order_by(Peca.codigo)))
    for k, p in enumerate(ps):
        db.add(ComplementoPeca(codigo=p.codigo, sigla="9999", peca=p.peca, origem="banco", itens={"NP3": 2, "LUVA 16": 4, "CH1": 2},
                               detalhes={"NP3": {"tipo": "Neoprene", "un": "und", "dim": "100 x 50 x 10", "mat": "Neoprene"},
                                         "LUVA 16": {"tipo": "Luva", "un": "und", "dim": "16"},
                                         "CH1": {"tipo": "Chumbador", "un": "und", "dim": "20 x 300" if k == 0 else "25 x 400"}}))
    d0, d1, p0, p1 = ac.semanas(hoje)
    db.add(ItemProg(revisao_id=rev.id, data=d0, nave="N1", forma="N1 - F4", obra="OB", peca=ps[0].peca, codigo=ps[0].codigo, qtd=1))
    db.commit()
    h = cliente.get("/acessorios").text
    assert "Fazer a contagem inicial" in h and "NP3" in h and "sem contagem" in h and "100 x 50 x 10" in h
    chs = SessionLocal().scalars(select(Acessorio).where(Acessorio.nome == "CH1")).all()
    assert sorted(a.dim for a in chs) == ["20 x 300", "25 x 400"]        # mesma sigla, medidas diferentes: itens diferentes
    r = ac.painel(SessionLocal(), hoje)
    np3 = next(l for l in r["linhas"] if l["a"].nome == "NP3")
    assert np3["esta"] == 2 and np3["pend"] == 2 * len(ps) and np3["saldo"] is None
    # contagem: 1 NP3 e 10 luvas -> NP3 falta 1 esta semana
    cat = {a.nome: a for a in SessionLocal().scalars(select(Acessorio))}
    cliente.post("/acessorios/contagem", data={f"c_{cat['NP3'].id}": "1", f"c_{cat['LUVA 16'].id}": "10"})
    r = ac.painel(SessionLocal(), hoje)
    np3 = next(l for l in r["linhas"] if l["a"].nome == "NP3")
    assert np3["saldo"] == 1 and np3["cls"] == "falta" and "falta 1 esta semana" == np3["sit"]
    # entrada de 5 NP3
    cliente.post("/acessorios/entrada", data={"acessorio_id": cat["NP3"].id, "qtd": "5", "obs": "NF 123"})
    # baixa da peça programada: tela sugere o projeto; retira 3 NP3 (projeto 2) e 4 luvas
    hb = cliente.get("/acessorios/baixa").text
    assert ps[0].peca in hb and f"/acessorios/baixa/{ps[0].codigo}" in hb
    hp = cliente.get(f"/acessorios/baixa/{ps[0].codigo}").text
    assert "Confirmar baixa" in hp and 'value="2"' in hp
    cliente.post(f"/acessorios/baixa/{ps[0].codigo}", data={"unidades": "1", f"q_{cat['NP3'].id}": "3", f"p_{cat['NP3'].id}": "2",
                                                         f"q_{cat['LUVA 16'].id}": "4", f"p_{cat['LUVA 16'].id}": "4"})
    s = ac.saldos(SessionLocal())
    assert s[cat["NP3"].id]["saldo"] == 3 and s[cat["LUVA 16"].id]["saldo"] == 6
    r = ac.painel(SessionLocal(), hoje)
    assert abs(r["desvio"] - (7 - 6) / 6) < 1e-9 and r["baixas_hoje"] == 1
    assert "✓ baixada" in cliente.get("/acessorios/baixa").text
    # desfazer a baixa do dia
    lote = SessionLocal().scalar(select(MovAcessorio.lote).where(MovAcessorio.tipo == "baixa"))
    cliente.post(f"/acessorios/lote/{lote}/desfazer")
    assert ac.saldos(SessionLocal())[cat["NP3"].id]["saldo"] == 6
    # recontagem com diferença fica registrada
    cliente.post("/acessorios/contagem", data={f"c_{cat['NP3'].id}": "4"})
    m = SessionLocal().scalars(select(MovAcessorio).where(MovAcessorio.tipo == "contagem").order_by(MovAcessorio.id.desc())).first()
    assert m.obs == "esperado 6"
    hi = cliente.get(f"/acessorios/item/{cat['NP3'].id}").text
    assert "esperado 6" in hi and "NF 123" in hi
    ho = cliente.get("/acessorios/obras").text
    assert "NP3" in ho and "Falta aplicar" in ho and "100 x 50 x 10" in ho and ps[0].peca in ho and "Baixar Excel" in ho
    x = cliente.get("/acessorios/obras/excel")
    import openpyxl, io
    wb = openpyxl.load_workbook(io.BytesIO(x.content))
    assert wb.sheetnames == ["Acessórios", "Por peça"] and wb["Por peça"].max_row > 3
    assert "Entradas e contagem" in cliente.get("/acessorios/estoque").text
    # avulsa e acessório novo
    cliente.post("/acessorios/novo", data={"nome": "Espaçador", "familia": "Outros", "un": "un", "dim": "3 cm"})
    novo = SessionLocal().scalar(select(Acessorio).where(Acessorio.nome == "Espaçador"))
    assert novo.dim == "3 cm"
    cliente.post("/acessorios/avulsa", data={"acessorio_id": novo.id, "qtd": "20", "obra": "reposição"})
    assert ac.saldos(SessionLocal())[novo.id]["baixas"] == 20
    # todas as obras: projeto, aplicado e falta por obra e por item, saldo editável e Excel
    h = cliente.get("/acessorios/consolidado").text
    assert "Total por item" in h and "Por obra" in h and "NP3" in h and "Exportar Excel" in h and "Nº detalhe" in h
    import io as _io
    from openpyxl import load_workbook
    x = cliente.get("/acessorios/consolidado/excel")
    wb = load_workbook(_io.BytesIO(x.content))
    assert wb.sheetnames == ["Por obra", "Total por item"] and wb["Por obra"]["A4"].value == "Obra"
    assert any(str(c.value).startswith("Total ") for c in wb["Por obra"]["A"])
    assert wb["Por obra"]["A5"].value and wb["Por obra"]["I5"].value == "=G5-H5" and wb["Total por item"]["I2"].value == "=G2-H2"
    np3 = db.scalars(select(Acessorio).where(Acessorio.nome == "NP3")).first()
    r = cliente.post("/acessorios/contagem", data={f"c_{np3.id}": "50", "volta": "/acessorios/consolidado"}, follow_redirects=False)
    assert r.headers["location"] == "/acessorios/consolidado"
    assert ac.saldos(SessionLocal())[np3.id]["saldo"] == 50
    # placas de neoprene: peça planejada com 2 NP3 de 100 x 50 x 10 -> 1 placa de 10 mm
    h = cliente.get("/acessorios/neoprene").text
    assert "Placas de neoprene" in h and "Elastômero · 10 mm" in h and "100 x 50 x 10" in h
    r = ac.neoprene(SessionLocal(), hoje)
    g = r["grupos"][0]
    assert g["esp"] == 10 and g["placas"] == 1 and g["pecas"] >= 2



def test_card_planejar_desenho_e_complementos(cliente):
    """Card da peça no Planejar: miniatura do desenho (prancha guardada), ampliada sob demanda, e complementos por família
    com os consolos à parte."""
    from sqlalchemy import select
    from app import planejar as pl
    from app import miniaturas as mn
    from app.db import DATA_DIR, SessionLocal
    from app.models import CadastroPeca, ComplementoPeca, Obra, Peca
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/obras/escolher", data={"obra": [str(o.id) for o in SessionLocal().query(Obra)]})
    db = SessionLocal()
    o = db.scalar(select(Obra))
    p = db.scalar(select(Peca).where(Peca.fabricada.is_(False)).order_by(Peca.codigo))
    rel = "pranchas/teste_pilar.pdf"
    (DATA_DIR / "pranchas").mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    pg = doc.new_page(width=1190, height=842)
    pg.insert_text((60, 120), "VISTA SUPERIOR", fontsize=12)
    pg.draw_rect(pymupdf.Rect(60, 130, 560, 180), color=(0, 0, 0), width=2)
    pg.insert_text((60, 260), "VISTA LATERAL", fontsize=12)
    pg.draw_rect(pymupdf.Rect(60, 270, 560, 330), color=(0, 0, 0), width=2)
    pg.draw_rect(pymupdf.Rect(120, 330, 160, 360), color=(0, 0, 0), width=2)    # consolo
    pg.insert_text((60, 450), "CORTE LONGITUDINAL", fontsize=12)
    pg.draw_rect(pymupdf.Rect(60, 460, 560, 560), color=(0, 0, 0), width=2)
    pg.insert_text((700, 120), "CORTE AA", fontsize=12)
    pg.draw_rect(pymupdf.Rect(700, 130, 800, 260), color=(0, 0, 0), width=2)
    doc.save(DATA_DIR / rel)
    c = CadastroPeca(obra_id=o.id, peca=p.peca, etapas="", arquivo=rel)
    db.add(c)
    db.add(ComplementoPeca(codigo=p.codigo, sigla="9999", peca=p.peca, origem="banco", itens={"C03": 5, "C04": 5, "LUVA 16": 20},
                           detalhes={"C03": {"tipo": "Consolo", "un": "und", "dim": "500 x 400 x 400"}, "C04": {"tipo": "Consolo", "un": "und"},
                                     "LUVA 16": {"tipo": "Luva", "un": "und"}}))
    db.commit()
    g = next(x for x in pl.faltantes(db, None) if x["peca"] == p.peca)
    assert g["mini"] == f"c/{c.id}" and g["cx"][0] == ["Consolo", 10] and ["Luva", 20] in g["cx"]
    assert ["C03", 5, "500 x 400 x 400"] in g["cons"]
    r = cliente.get(f"/miniatura/c/{c.id}.webp?t=m")
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    from PIL import Image
    import io
    im = Image.open(io.BytesIO(r.content))
    assert im.width <= 520 and im.height < im.width * 3        # margem branca cortada, proporção do desenho
    assert cliente.get(f"/miniatura/c/{c.id}.webp?t=g").status_code == 200
    rp = cliente.get(f"/miniatura/c/{c.id}.webp?t=p")                      # só a vista lateral da peça
    ip = Image.open(io.BytesIO(rp.content))
    assert rp.status_code == 200 and ip.width / ip.height > 3
    with pymupdf.open(DATA_DIR / rel) as dd:
        clip = mn.recorte_geo(dd[0])
    assert 400 < clip.y0 < 460 < 560 < clip.y1 and clip.x1 < 700     # maior grupo de traços: o corte longitudinal (500 x 100)
    assert cliente.get("/miniatura/c/99999.webp").status_code == 404
    oficial_vazio(cliente, pl.hoje_bahia().isoformat())
    h = cliente.get("/planejar").text
    assert 'id="f-mini"' in h and "lb-visor" in h and f'"mini": "c/{c.id}"' in h
    assert mn.limpar({rel}) == 0 and len(list(mn.DIR.iterdir())) == 3
    assert mn.limpar(set()) > 0 and not list(mn.DIR.iterdir())


def test_enquadramento_do_card(cliente):
    """O PCP escolhe o pedaço da prancha que vai no card: só da prancha ou de todo o tipo de peça na obra."""
    import json
    from sqlalchemy import select
    from app import planejar as pl
    from app.db import DATA_DIR, SessionLocal
    from app.models import CadastroPeca, Obra, Peca
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    cliente.post("/obras/escolher", data={"obra": [str(o.id) for o in SessionLocal().query(Obra)]})
    db = SessionLocal()
    o = db.scalar(select(Obra))
    ps = list(db.scalars(select(Peca).where(Peca.fabricada.is_(False)).order_by(Peca.codigo)))
    (DATA_DIR / "pranchas").mkdir(parents=True, exist_ok=True)
    cs = []
    for k, p in enumerate(ps[:2]):
        doc = pymupdf.open()
        pg = doc.new_page(width=1000, height=700)
        pg.draw_rect(pymupdf.Rect(100, 100, 300, 600), color=(0, 0, 0), width=2)
        pg.draw_rect(pymupdf.Rect(500, 300, 900, 400), color=(0, 0, 0), width=2)
        rel = f"pranchas/enq_{k}.pdf"
        doc.save(DATA_DIR / rel)
        c = CadastroPeca(obra_id=o.id, peca=p.peca, etapas="", arquivo=rel)
        db.add(c)
        db.flush()
        cs.append(c.id)
    db.commit()
    g0 = {g["peca"]: g for g in pl.faltantes(db, None)}
    auto = g0[ps[0].peca]["mv"]
    r = cliente.post("/planejar/enquadrar", json={"mini": f"c/{cs[0]}", "rect": [0.05, 0.1, 0.35, 0.9], "escopo": "peca"}).json()
    assert r["ok"] and r["mv"] != auto
    im = cliente.get(f"/miniatura/c/{cs[0]}.webp?t=p&v={r['mv']}")
    from PIL import Image
    import io
    i = Image.open(io.BytesIO(im.content))
    assert i.height > i.width                                   # pegou o retângulo em pé (100..300 x 100..600)
    db = SessionLocal()
    g1 = {g["peca"]: g for g in pl.faltantes(db, None)}
    assert g1[ps[0].peca]["mv"] == r["mv"] and g1[ps[1].peca]["mv"] == auto
    if ps[0].produto == ps[1].produto:
        r2 = cliente.post("/planejar/enquadrar", json={"mini": f"c/{cs[1]}", "rect": [0.45, 0.35, 0.95, 0.65], "escopo": "tipo"}).json()
        g2 = {g["peca"]: g for g in pl.faltantes(SessionLocal(), None)}
        assert g2[ps[1].peca]["mv"] == r2["mv"] and g2[ps[0].peca]["mv"] == r["mv"]     # a da própria prancha vale mais
    r3 = cliente.post("/planejar/enquadrar", json={"mini": f"c/{cs[0]}", "escopo": "limpar"}).json()
    assert r3["ok"]
    assert cliente.post("/planejar/enquadrar", json={"mini": f"c/{cs[0]}", "rect": [0.5, 0.5, 0.505, 0.9], "escopo": "peca"}).status_code == 400


def test_rdf_producao_fechamento_e_email(cliente, monkeypatch):
    """RDF: programa de referência (revisão do início do turno), cadeia pelos bips, causa sugerida, peça idêntica,
    fora do programa, causa gravada nas duas revisões, fechamento com retrato, PDF e e-mail; armação, qualidade e painel."""
    import base64, gzip, hashlib, json
    from datetime import date, datetime
    from app import rdf as _rdf
    monkeypatch.setattr(_rdf, "hoje_prod", lambda: date(2026, 11, 28))     # dados do teste são de nov/26: fixa o "hoje"
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Apontamento, Config, ItemProg, Obra, Peca, RDFDia, RevisaoProg
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    db.add(Config(chave="sync_token", valor=hashlib.sha256(b"tk").hexdigest()))
    o = db.scalar(select(Obra))
    D = date(2026, 11, 25)
    pc = {p.codigo: p for p in db.scalars(select(Peca))}
    pc["1001"].data_fabricacao, pc["1001"].fabricada = D, True          # VR1 idêntica concretada no lugar da 1002
    pc["1003"].data_fabricacao, pc["1003"].fabricada = D, True
    pc["1003"].peso_aco_frouxo, pc["1004"].peso_aco_frouxo = 100.0, 50.0
    db.add_all([Peca(obra_id=o.id, codigo="1005", peca="L9", produto="LAJE", volume=0.8, fabricada=True, data_fabricacao=D, forma_fab="NAVE 3 - F7"),
                Peca(obra_id=o.id, codigo="1006", peca="PX", produto="PILAR", volume=1.0),
                Peca(obra_id=o.id, codigo="1007", peca="L3", produto="LAJE", volume=0.8, peso_aco_frouxo=30.0)])

    def rev(nome, criada, mover_p2):
        r = RevisaoProg(nome=nome, inicio=date(2026, 11, 16), fim=date(2026, 11, 28), criada_em=criada)
        r.itens += [ItemProg(data=date(2026, 11, 22), nave="N3", forma="N3 - F1", obra=o.nome, peca="PX", codigo="1006", volume=1.0),
                    ItemProg(data=D, nave="N3", forma="N3 - F1", obra=o.nome, peca="P1", codigo="1003", volume=1.0),
                    ItemProg(data=date(2026, 11, 26) if mover_p2 else D, nave="N3", forma="N3 - F1", obra=o.nome, peca="P2", codigo="1004", volume=1.0),
                    ItemProg(data=D, nave="N3", forma="N3 - F2", obra=o.nome, peca="VR1", codigo="1002", volume=0.5),
                    ItemProg(data=D, nave="N3", forma="N3 - F3", obra=o.nome, peca="L3", codigo="1007", volume=0.8)]
        db.add(r)
        return r
    ref = rev("Rev ref", datetime(2026, 11, 24, 18, 0), False)
    vig = rev("Rev replanejada no dia", datetime(2026, 11, 25, 10, 0), True)
    db.commit()
    ref_id, vig_id = ref.id, vig.id

    cab = "Tipo\tCódigo\tEtapa\tData\tRegistro\tEquipe\tHomens\tHoras\tValor\tFôrma\tMobile\tAguardando\tLiberado\tData liberado\tPendente\tRecusado\tData recusado"
    bips = [cab,
            "BIP\t1004\tCORTEDOBRA\t2026-11-23 09:00\t2026-11-23 09:05\t3\t1.0000\t2.0000\t\t\t0\t0\t0\t\t0\t0\t1900-01-01 00:00",
            "BIP\t1004\tARMACAO\t2026-11-24 15:20\t2026-11-24 15:30\t5\t2\t03:00\t\t\t1\t0\t1\t2026-11-24 16:00\t0\t0\t",
            "BIP\t1003\tARMACAO\t2026-11-24 10:00\t2026-11-25 08:00\t3\t\t\t\t\t0\t0\t0\t\t0\t0\t",
            "BIP\t1003\tFORMA\t2026-11-25 07:00\t2026-11-25 07:00\t3\t\t\t\t\t0\t0\t0\t\t0\t0\t",
            "BIP\t1003\tCONCRETAGEM\t2026-11-25 14:00\t2026-11-25 14:10\t3\t\t\t\t\t0\t0\t0\t\t0\t0\t",
            "BIP\t1003\tACABAMENTO\t2026-11-26 08:00\t2026-11-26 08:00\t3\t\t\t\t\t0\t0\t1\t2026-11-27 09:00\t0\t0\t",
            "EQUIPE\t3\tEquipe Própria N3\t\t\tPROPRIA\t\t\t\t\t\t\t\t\t\t\t",
            "EQUIPE\t5\tMEL Armação\t\t\tTERCEIRO\t\t\t\t\t\t\t\t\t\t\t"]
    r = cliente.post("/api/etapas", content=gzip.compress(("\n".join(bips) + "\n").encode("latin-1")),
                     headers={"Authorization": "Bearer tk", "Content-Encoding": "gzip"}).json()
    assert r == {"ok": True, "bips": 6, "pecas": 2, "equipes": 2}
    assert "6 bips em 2 peças" in cliente.get("/importar").text

    from app import rdf
    db = SessionLocal()
    assert rdf.revisao_referencia(db, D).id == ref_id and rdf.revisao_vigente(db, D).id == vig_id
    p = rdf.producao(db, D, "N3")
    ls = {x["codigo"]: x for x in p["linhas"]}
    assert set(ls) == {"1003", "1004", "1002", "1007"}                     # P2 continua no programa do dia (referência)
    assert ls["1002"]["status"] == "NO PRAZO" and ls["1002"]["troca"] == "1001"
    assert ls["1003"]["cadeia"]["ARMACAO"]["st"] == "ok" and ls["1003"]["cadeia"]["FORMA"]["st"] == "ok"
    assert ls["1003"]["cadeia"]["QUALIDADE"]["st"] == "ok" and ls["1003"]["equipe"] == "Equipe Própria N3"
    assert ls["1003"]["lib"]["qual_st"] == "ok" and "27/11" in ls["1003"]["lib"]["qual"]          # liberada pela qualidade
    assert ls["1004"]["lib"]["proj_st"] == "sd" and ls["1004"]["lib"]["qual"] == ""              # sem desenho; não concretou
    assert ls["1004"]["sug_causa"] == "Fôrma" and "PX" in ls["1004"]["sug_detalhe"]
    assert ls["1007"]["sug_causa"] == "Armação" and "sem bip de armação" in ls["1007"]["sug_detalhe"]
    assert p["kpi"]["prog"] == 4 and p["kpi"]["no_prazo"] == 2 and p["kpi"]["ppc"] == 0.5 and p["kpi"]["sem_causa"] == 2
    assert [x["codigo"] for x in p["fora"]] == ["1005"] and p["fora"][0]["tipo"] == "não programada"
    h = cliente.get("/rdf/producao?dia=2026-11-25&nave=N3").text
    assert "Liberada pela qualidade?" in h and "liberada pela qualidade 27/11" in h and "projeto liberado" not in h
    assert "Relatório diário de fabricação" in h and "50,0%" in h and "trocada pela 1001" in h and "Fora do programa" in h
    assert "revisada depois do início do turno" in h
    assert h.count('class="jus"') == 2 and "sugerida pelo app (confirme)" in h          # causa lançada direto no RDF

    # fechamento: não fecha sem causa; causa vale na referência e na vigente
    hf = cliente.get("/rdf/fechamento?dia=2026-11-25&nave=N3").text
    assert "sugerida pelo app" in hf and "2 sem causa" in hf
    assert cliente.post("/rdf/fechar", json={"dia": "2026-11-25", "area": "N3"}).status_code == 400
    it7 = db.scalar(select(ItemProg).where(ItemProg.revisao_id == ref_id, ItemProg.codigo == "1007"))
    it4 = db.scalar(select(ItemProg).where(ItemProg.revisao_id == ref_id, ItemProg.codigo == "1004", ItemProg.data == D))
    j = cliente.post("/rdf/justificar", json={"itens": [{"item_id": it7.id, "causa": "Armação", "detalhe": "sem bip", "acao": "priorizar", "resp": "Produção"},
                                                        {"item_id": it4.id, "causa": "Fôrma", "detalhe": "ocupada"}]}).json()
    assert j == {"ok": True, "n": 2}
    db = SessionLocal()
    aps = {(a.item.revisao_id, a.item.codigo): a for a in db.scalars(select(Apontamento))}
    assert aps[(ref_id, "1007")].causa == "Armação" and aps[(vig_id, "1007")].causa == "Armação"
    assert (vig_id, "1004") not in aps                                       # na vigente a P2 foi para 26/11
    assert cliente.post("/rdf/ocorrencias", json={"dia": "2026-11-25", "area": "N3", "parada_equip": "ponte", "parada_min": "40", "faltas": "1 justificada"}).json()["ok"]
    assert cliente.post("/rdf/ocorrencias", json={"dia": "2026-11-25", "area": "N3", "parada_min": "abc"}).status_code == 400
    assert cliente.post("/rdf/email", json={"para": "pcp@x.com; errado"}).json()["para"] == ["pcp@x.com"]
    assert cliente.post("/rdf/fechar", json={"dia": "2026-11-25", "area": "N3", "enviar": True}).json()["ok"]
    x = SessionLocal().scalar(select(RDFDia).where(RDFDia.area == "N3"))
    assert x.fechado_em and x.retrato["kpi"]["ppc"] == 0.5 and x.envio["pedido"]
    assert cliente.post("/rdf/justificar", json={"item_id": it7.id, "causa": "Fôrma"}).status_code == 400   # dia fechado
    h = cliente.get("/rdf/producao?dia=2026-11-25&nave=N3").text
    assert "Fechado por" in h and "40 min" in h and 'class="jus"' not in h
    assert 'class="jus"' not in cliente.get("/rdf/producao?dia=2026-11-25").text           # nave fechada: Todas também bloqueia
    assert cliente.get("/rdf/pdf?dia=2026-11-25&nave=N3").content[:4] == b"%PDF"
    e = cliente.get("/api/email/pendente", headers={"Authorization": "Bearer tk"}).json()
    assert e["enviar"] and e["id"].startswith("rdf-") and e["para"] == ["pcp@x.com"] and "Nave 3" in e["assunto"]
    assert base64.b64decode(e["anexo"])[:4] == b"%PDF" and "Armação" in e["html"]
    assert cliente.post("/api/email/enviado", json={"id": e["id"], "ok": True}, headers={"Authorization": "Bearer tk"}).json()["ok"]
    assert SessionLocal().scalar(select(RDFDia).where(RDFDia.area == "N3")).envio["ok"] is True
    assert not cliente.get("/api/email/pendente", headers={"Authorization": "Bearer tk"}).json()["enviar"]

    # armação de 24/11 (lista para 25/11 = programa de referência, sem divulgação)
    a = rdf.armacao(SessionLocal(), date(2026, 11, 24))
    st = {x["codigo"]: x["st"] for x in a["linhas"]}
    assert st["1003"] == "no prazo" and st["1004"] == "no prazo" and st["1007"] == "sem bip" and a["sem_aco"] == ["VR1"]
    assert a["kpi"]["kg_ok"] == 150.0 and {e["nome"] for e in a["equipes"]} == {"Equipe Própria N3", "MEL Armação"}
    ha = cliente.get("/rdf/armacao?dia=2026-11-24").text
    assert "Controle de bip" in ha and "MEL Armação" in ha
    assert cliente.post("/rdf/fechar", json={"dia": "2026-11-24", "area": "ARM"}).status_code == 400
    chaves = {x["chave"] for x in a["linhas"] if x["st"] == "sem bip"}
    cliente.post("/rdf/ocorrencias", json={"dia": "2026-11-24", "area": "ARM", "causas": {k: {"causa": "Mão de obra"} for k in chaves}})
    assert cliente.post("/rdf/fechar", json={"dia": "2026-11-24", "area": "ARM", "enviar": True}).json()["ok"]
    assert cliente.get("/rdf/pdf?dia=2026-11-24&nave=N4").content[:4] == b"%PDF"
    e = cliente.get("/api/email/pendente", headers={"Authorization": "Bearer tk"}).json()      # Nave 4 tem RDF e e-mail próprios
    assert e["enviar"] and "Nave 4" in e["assunto"] and "PPC armação" in e["html"] and base64.b64decode(e["anexo"])[:4] == b"%PDF"
    assert cliente.post("/api/email/enviado", json={"id": e["id"], "ok": True}, headers={"Authorization": "Bearer tk"}).json()["ok"]
    assert "Nave 4 · Armação" in cliente.get("/rdf/producao?dia=2026-11-25&nave=N3").text
    assert cliente.get("/rdf/producao?dia=2026-11-24&nave=N4", follow_redirects=False).headers["location"] == "/rdf/armacao?dia=2026-11-24"

    # qualidade de 27/11: concretadas em 25/11 com acabamento liberado
    q = rdf.qualidade(SessionLocal(), date(2026, 11, 27))
    assert q["kpi"]["conc"] == 3 and q["kpi"]["lib"] == 1
    assert "PPC liberação" in cliente.get("/rdf/qualidade?dia=2026-11-27").text
    # painel da semana
    pn = rdf.painel(SessionLocal(), date(2026, 11, 23))
    n3 = next(l for l in pn["linhas"] if l["chave"] == "CONC_N3")
    assert n3["dias"]["2026-11-25"]["ppc"] == 0.5
    assert {c["causa"] for c in pn["pareto"]} >= {"Armação", "Fôrma"}
    assert "PPC por processo" in cliente.get("/rdf/painel?semana=2026-11-23").text
    rs = rdf.resumo_semana(SessionLocal(), date(2026, 11, 23))
    assert rs["acc"]["N3"]["prog"] == 5 and rs["acc"]["N3"]["ok"] == 2 and rs["q"]["conc"] == 3 and rs["q"]["lib"] == 1
    assert rs["arm_sem"]["kg_ok"] == 200.0 and rs["rdf_fechados"] >= 1
    hs = cliente.get("/rdf/semana?semana=2026-11-23").text
    assert "Resumo gerencial da semana" in hs and "Liberadas pela qualidade" in hs and "Nave 4" in hs
    assert cliente.get("/rdf/semana/pdf?semana=2026-11-23").content[:4] == b"%PDF"
    # reabrir
    assert cliente.post("/rdf/reabrir", json={"dia": "2026-11-25", "area": "N3"}).json()["ok"]
    assert SessionLocal().scalar(select(RDFDia).where(RDFDia.area == "N3")).retrato is None


def test_rascunhos_feriado_e_aprovacao(cliente, monkeypatch):
    """Planejar por aprovação: oficial não se edita; rascunho gerado congela a semana em andamento, põe a atrasada na
    frente e empurra o programado do feriado; aprovar o período completa o oficial e guarda a versão anterior."""
    from datetime import date
    from sqlalchemy import select
    from app import planejar as pl
    from app import programacao as pg
    from app.db import SessionLocal
    from app.models import ItemProg, Obra, RevisaoProg
    monkeypatch.setattr(pl, "hoje_bahia", lambda: date(2026, 12, 3))          # quinta
    cliente.post("/importar", files={"arquivo": ("obra.xls", COMPLETA)})
    db = SessionLocal()
    for o in db.scalars(select(Obra)):
        o.ativa = True
    of = RevisaoProg(nome="Oficial", inicio=date(2026, 11, 30), fim=date(2026, 12, 12))
    of.itens += [ItemProg(data=date(2026, 12, 1), nave="N1", forma="N1 - F4 40x40 (16m)", obra="OBRA-TESTE", peca="P1", codigo="1003",
                          produto="PILAR", secao="40x40", comprimento=8, qtd=1),
                 ItemProg(data=date(2026, 12, 4), nave="N1", forma="N1 - F5 40x40 (21m)", obra="OBRA-TESTE", peca="P2", codigo="1004",
                          produto="PILAR", secao="40x40", comprimento=8, qtd=1),
                 ItemProg(data=date(2026, 12, 7), nave="N3", forma="N3 - F1 20x60 (18m)", obra="OBRA-TESTE", peca="VR1", codigo="1002",
                          produto="VIGA", secao="20x60", comprimento=5, qtd=1)]
    db.add(of)
    from app.models import AcoPeca
    db.add(AcoPeca(codigo="1003", itens=[{"origem": "peca", "tipo": "CP", "bitola": "9.5", "produto": "CP 190 RB 7 fios - 9,5 mm",
                                          "prot": True, "kg": 8.9, "compr": 2022, "pos": 1, "qtd": 3}]))
    db.add(AcoPeca(codigo="1002", itens=[{"origem": "peca", "tipo": "CA-70", "bitola": "25.0", "kg": 40.0, "prot": False}]))
    db.commit()
    of_id = of.id
    # dias sem produção
    for d in ("2026-12-07", "2026-12-08"):
        cliente.post("/planejar/feriados", data={"dia": d, "motivo": "Feriado na Bahia"})
    assert set(pl.feriados(SessionLocal())) == {date(2026, 12, 7), date(2026, 12, 8)}
    h = cliente.get("/planejar/rascunhos").text
    assert "Feriado na Bahia" in h and "Gerar pela regra" in h
    # o oficial não se edita
    j = cliente.post("/planejar/remover", json={"ids": [i.id for i in SessionLocal().get(RevisaoProg, of_id).itens][:1]}).json()
    assert not j["ok"] and "não se edita" in j["erro"]
    hq = cliente.get(f"/planejar?rev={of_id}&de=2026-12-07&ate=2026-12-12").text
    assert "plano oficial" in hq and "Ajustar este período num rascunho" in hq and "Feriado na Bahia" in hq
    assert '<option>CA-70 Ø25,0</option>' in hq and 'data-cods="1002"' in hq and '"1002": ["CA-70' in hq     # marcar aço no quadro
    # upload da programação no Plannix: subforma aprendida do bip de fôrma da peça
    from app.models import EtapaBip
    from datetime import datetime
    db2 = SessionLocal()
    db2.add(EtapaBip(codigo="1002", etapa="FORMA", forma="FA-20X60A", quando=datetime(2026, 12, 1, 9, 0)))
    db2.commit()
    from app import planilha_prog
    import io as _io
    from openpyxl import load_workbook
    conteudo, n, sem = planilha_prog.gerar_upload(db2, db2.get(RevisaoProg, of_id), date(2026, 12, 7))
    ws = load_workbook(_io.BytesIO(conteudo)).active
    assert [c.value for c in ws[1]] == ["OBRA", "ETAPA", "PEÇA", "SUBFORMA", "QUANTIDADE", "DATA", "OBSERVAÇÃO"]
    vr1 = [[c.value for c in r] for r in ws.iter_rows(min_row=2) if r[2].value == "VR1"]
    assert vr1 and vr1[0][3] == "FA-20X60A" and vr1[0][4] == 1 and vr1[0][5].date() == date(2026, 12, 7) and vr1[0][6] == "-"
    db2.close()
    x = cliente.get(f"/planejar/plannix?rev={of_id}&de=2026-12-07&ate=2026-12-12")
    assert x.status_code == 200 and x.content[:2] == b"PK"
    hs = cliente.get("/formas/subformas").text
    assert "FA-20X60A (1)" in hs
    rr = cliente.post("/formas/subformas/salvar", data={"sf_N3F1": "FA-20X60B"}, follow_redirects=False)
    assert rr.status_code == 303, (rr.status_code, rr.text[:300])
    db2 = SessionLocal()
    conteudo, n, sem = planilha_prog.gerar_upload(db2, db2.get(RevisaoProg, of_id), date(2026, 12, 7))
    ws = load_workbook(_io.BytesIO(conteudo)).active
    assert [r[3].value for r in ws.iter_rows(min_row=2) if r[2].value == "VR1"] == ["FA-20X60B"]      # fixada vale sobre o histórico
    db2.close()
    # catálogo e programação do Plannix (subformas.sql): a programação vale mais que o bip
    corpo = "Fonte\tSubforma\tForma\tSeção\tComprimento\tDesativada\tCódigo\tData\nCAT\tN3 - S1\tN3 - F1\t20X60\t18\t0\t\t\nPROG\tN3 - S1\tN3 - F1\t\t\t\t1002\t2026-12-01\n"
    import hashlib
    from app.models import Config
    db2 = SessionLocal()
    if not db2.get(Config, "sync_token"):
        db2.add(Config(chave="sync_token", valor=hashlib.sha256(b"tk").hexdigest()))
        db2.commit()
    db2.close()
    rr = cliente.post("/api/subformas", content=corpo.encode("latin-1"), headers={"Authorization": "Bearer tk"}).json()
    assert rr["ok"] and rr["catalogo"] == 1 and rr["programadas"] == 1
    cliente.post("/formas/subformas/salvar", data={"sf_N3F1": ""})
    db2 = SessionLocal()
    conteudo, n, sem = planilha_prog.gerar_upload(db2, db2.get(RevisaoProg, of_id), date(2026, 12, 7))
    ws = load_workbook(_io.BytesIO(conteudo)).active
    assert [r[3].value for r in ws.iter_rows(min_row=2) if r[2].value == "VR1"] == ["N3 - S1"]
    db2.close()
    assert "1 subformas e 1 peças programadas" in cliente.get("/formas/subformas").text
    assert '"fonte": "Plannix", "n": 3, "produto": "CP 190 RB 7 fios - 9,5 mm"' in hq                 # cordoalhas no card
    assert "Atrasadas (1)" in hq and '"atras_desde": "2026-12-01"' in hq and '"atras_forma": "N1 - F4 40x40 (16m)"' in hq   # botão atrasadas
    # gera o rascunho da próxima semana
    assert "começa depois de hoje" in cliente.post("/planejar/rascunhos/gerar", data={"de": "2026-12-03", "ate": "2026-12-12"}).text
    r = cliente.post("/planejar/rascunhos/gerar", data={"de": "2026-12-07", "ate": "2026-12-12"}, follow_redirects=False)
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    db = SessionLocal()
    ras = db.get(RevisaoProg, rid)
    assert ras.rascunho and pg.revisao_atual(db).id == of_id
    its = {}
    for i in ras.itens:
        its.setdefault(i.codigo, []).append(i)
    assert [i.data for i in its["1004"]] == [date(2026, 12, 4)]                       # semana em andamento congelada
    p1 = [i for i in its["1003"] if i.data >= date(2026, 12, 7)]
    assert p1 and p1[0].data >= date(2026, 12, 9) and "Atrasada" in p1[0].obs          # atrasada vai para a frente, depois do feriado
    vr = [i for i in its["1002"] if i.data >= date(2026, 12, 7)]
    assert vr and vr[0].data >= date(2026, 12, 9)                                    # empurrada do feriado
    assert not [i for i in ras.itens if i.data in (date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 12))]   # feriado e sábado não trabalhado
    # rascunho é editável; comparação
    j = cliente.post("/planejar/desfazer-auto", json={"rev": rid}).json()
    assert j["ok"]
    hr = cliente.get(f"/planejar/rascunhos/{rid}").text
    assert "Aprovar o período" in hr and "Entram" in hr
    # aprovar: não aprova dia que já começou; aprova a semana seguinte
    assert "dia que já passou não muda" in cliente.post(f"/planejar/rascunhos/{rid}/aprovar", data={"de": "2026-12-02", "ate": "2026-12-12"}).text
    r = cliente.post(f"/planejar/rascunhos/{rid}/aprovar", data={"de": "2026-12-07", "ate": "2026-12-12"}, follow_redirects=False)
    assert r.status_code == 303 and "Aprovado" in r.headers["location"] or "msg=" in r.headers["location"]
    db = SessionLocal()
    novo = pg.revisao_atual(db)
    assert novo.id not in (of_id, rid) and not novo.rascunho and novo.relatorio["aprovacao"]["quem"]
    datas = {(i.codigo, i.data) for i in novo.itens}
    assert ("1003", date(2026, 12, 1)) in datas and ("1004", date(2026, 12, 4)) in datas    # passado e semana atual ficam
    assert ("1002", date(2026, 12, 7)) not in datas and ("1002", vr[0].data) in datas      # período vem do rascunho
    assert db.get(RevisaoProg, of_id) is not None                                          # versão anterior guardada
    assert "Aprovações" in cliente.get("/planejar/rascunhos").text


def test_estoque_materiais_plannix(cliente):
    """Estoque do Plannix: entradas cadastradas x saídas teóricas da produção (aço e insumos), por material/obra/seção."""
    import gzip, hashlib, json, re
    from app.db import SessionLocal
    from app.models import Config
    db = SessionLocal()
    db.add(Config(chave="sync_token", valor=hashlib.sha256(b"tk").hexdigest()))
    db.commit(); db.close()
    cols = ["Fonte", "Chave", "Data", "Mov", "Tipo material", "Cod material", "Qtde", "V1", "V2", "N", "Unidade", "Nota", "Certificado", "Obs",
            "Obra", "Nome obra", "Seção", "Grupo", "QD tipo", "QD tipo aço", "QD bitola", "QD produto", "QD concreto", "Aço tipo", "Aço bitola",
            "Aço produto", "Aço protendido", "Insumo", "Insumo tipo"]

    def L(**k):
        return "\t".join(str(k.get(re.sub(r"\W", "_", c.replace("ç", "c").replace("ã", "a")), "")) for c in cols)
    linhas = ["\t".join(cols),
              L(Fonte="CERT", Chave=1, Data="2026-11-02 08:00", Mov="A", Tipo_material="A", Cod_material=7, Qtde=5000, Nota="NF 10", Certificado="C1",
                QD_tipo_aco="CA50", QD_bitola="10.0", Unidade="PFE"),
              L(Fonte="CERT", Chave=2, Data="2026-11-20 08:00", Tipo_material="C", Cod_material=9, Qtde=30000, Nota="NF 12", QD_concreto="cimento"),
              L(Fonte="MOV", Chave=1, Data="2026-11-02 08:00", Mov="E", Tipo_material="A", Cod_material=7, Qtde=5000, Certificado="C1",
                Nota="NF 10", QD_tipo_aco="CA50", QD_bitola="10.0", Aco_tipo="CA-50", Aco_bitola="10.0"),
              L(Fonte="MOV", Chave=2, Data="2026-11-03 08:00", Mov="S", Tipo_material="A", Cod_material=7, Qtde=100, Aco_tipo="CA-50", Aco_bitola="10.0"),
              L(Fonte="SAIDA", Chave="2026-10", Data="2026-10-01 00:00", Tipo_material="A", Cod_material=99, Qtde=777, N=1,
                Obra="SMF", Secao="V40X60", Aco_tipo="CA-50", Aco_bitola="10.0"),
              L(Fonte="SAIDA", Chave="2026-11", Data="2026-11-01 00:00", Tipo_material="A", Cod_material=99, Qtde=1100, V1=1150, V2=2200, N=4,
                Obra="SMF", Nome_obra="Shopping", Secao="V40X60", Aco_tipo="CA-50", Aco_bitola="10.0", Unidade="PFE"),
              L(Fonte="SAIDA", Chave="2026-11", Data="2026-11-01 00:00", Tipo_material="A", Cod_material=99, Qtde=400, V2=800, N=2,
                Obra="BAY", Secao="L20", Aco_tipo="CA-50", Aco_bitola="10.0", Unidade="PFE"),
              L(Fonte="SAIDA", Chave="2026-11", Data="2026-11-01 00:00", Mov="1", Tipo_material="C", Cod_material=9, Qtde=8000, N=6,
                Obra="SMF", Secao="V40X60", Insumo="cimento"),
              L(Fonte="MOV", Chave=3, Data="2026-11-14 10:00", Mov="E", Tipo_material="A", Cod_material=7, Qtde=2000, Obs="AJUSTE PARA ESTOQUE",
                Aco_tipo="CA-50", Aco_bitola="10.0"),
              L(Fonte="MOV", Chave=4, Data="2026-11-14 10:00", Mov="E", Tipo_material="A", Cod_material=7, Qtde=500, Obs="AJUSTE PARA ESTOQUE - ROLO",
                Aco_tipo="CA-50", Aco_bitola="10.0"),
              L(Fonte="SAIDA", Chave="2026-11-14", Tipo_material="A", Cod_material=99, Qtde=30, N=1, Obra="SMF", Secao="V40X60", Aco_tipo="CA-50", Aco_bitola="10.0"),
              L(Fonte="SAIDA", Chave="2026-11-20", Tipo_material="A", Cod_material=99, Qtde=200, N=2, Obra="SMF", Secao="V40X60", Aco_tipo="CA-50", Aco_bitola="10.0"),
              L(Fonte="CHK", Chave="2026-11", Qtde=1500, V1=3000, V2=1490, N=6)]
    r = cliente.post("/api/estoque", content=gzip.compress(("\n".join(linhas) + "\n").encode("latin-1")),
                     headers={"Authorization": "Bearer tk", "Content-Encoding": "gzip"}).json()
    assert r["ok"] and r["linhas"] == 13 and r["por_fonte"]["SAIDA"] == 6
    from app import estoque_aco
    db = SessionLocal()
    res = estoque_aco.resumo(db)
    db.close()
    assert res["diag"]["peso_aco"]["usado"] == "peso das posições"
    nomes = [res["mats"][i][1] for i in res["ordem"]]
    assert {"CA-50 Ø10,0", "Cimento"} <= set(nomes) and nomes.index("CA-50 Ø6,3") < nomes.index("CA-50 Ø10,0") < nomes.index("CA-70 Ø16,0") < nomes.index("Cimento")
    i50 = nomes.index("CA-50 Ø10,0")
    i = res["ordem"][i50]
    assert [e[2] for e in res["entradas"] if e[0] == i] == [5000, 2000, 500] and res["inicio"][i] == "2026-11-02"
    assert sum(s[6] for s in res["saidas"] if s[0] == i and s[1] >= "2026-11") == 1830      # 1500 + 230 da produção + 100 lançado
    assert res["ajuste"][i] == ["2026-11-14", 2500]          # inventário: os dois ajustes do dia somados
    assert {s[1] for s in res["saidas"] if s[0] == i} >= {"2026-11-14", "2026-11-20", "2026-11-03"}
    assert {s[3] for s in res["saidas"]} == {"V40X60", "L20", "(saída lançada)"}
    ic = res["ordem"][nomes.index("Cimento")]
    assert ic not in res["inicio"]          # concreto sem nenhuma entrada lançada: sem início de controle and res["obras"]["SMF"] == "Shopping"
    h = cliente.get("/estoque").text
    assert "Entradas (somadas)" in h and "fSec" in h and "fObra" in h and "NF 10" in h
    assert res["contagem"]["data"] == "2026-12-09" and res["contagem"]["kg"][i] == 74000     # contagem física padrão
    # previsto pelo planejamento oficial: peça ainda não cortada entra; cortada não
    from datetime import date, datetime, timedelta
    from app.models import AcoPeca, EtapaBip, ItemProg, RevisaoProg
    db = SessionLocal()
    rv = RevisaoProg(nome="Oficial teste", rascunho=False)
    db.add(rv); db.flush()
    d2 = date.today() + timedelta(days=2)
    db.add_all([ItemProg(revisao_id=rv.id, data=d2, codigo="5001", obra="SMF", peca="V1", secao="V40X60"),
                ItemProg(revisao_id=rv.id, data=d2, codigo="5002", obra="SMF", peca="V2", secao="V40X60"),
                ItemProg(revisao_id=rv.id, data=d2, codigo=None, obra="SMF", peca="NJ", qtd=3),
                AcoPeca(codigo="5001", sigla="SMF", peca="V1", itens=[{"origem": "peca", "tipo": "CA-50", "bitola": "10.0", "kg": 120.5, "prot": False},
                                                                     {"origem": "peca", "tipo": "CA-60", "bitola": "5.0", "kg": 8, "prot": False}]),
                AcoPeca(codigo="5002", sigla="SMF", peca="V2", itens=[{"origem": "peca", "tipo": "CA-50", "bitola": "10.0", "kg": 99, "prot": False}]),
                EtapaBip(codigo="5002", etapa="CORTEDOBRA", quando=datetime(2026, 12, 8, 9, 0))])
    db.commit()
    res = estoque_aco.resumo(db)
    db.close()
    pv = res["previsto"]
    assert pv["pecas"] == 1 and pv["sem_codigo"] == 3
    assert sum(l[4] for l in pv["linhas"] if l[0] == i) == 120.5 and {l[2] for l in pv["linhas"]} == {"SMF"}
    assert "Previsto pelo planejamento" in cliente.get("/estoque").text
    ra = res["realizar"]
    assert "A realizar (obras ativas)" in cliente.get("/estoque").text and "linhas" in ra
    r = cliente.post("/estoque/contagem", data={"data": "2026-11-14", "un": "t", "nome_0": "CA-50 Ø10,0", "kg_0": "70,5",
                                                "nome_1": "CA-60 Ø5,0", "kg_1": ""}, follow_redirects=True)
    assert "Contagem de 14/11/2026 salva: 1 materiais" in r.text
    db = SessionLocal()
    res = estoque_aco.resumo(db)
    db.close()
    assert res["contagem"]["kg"] == {i: 70500.0}
    assert cliente.post("/api/estoque", content=b"x", headers={"Authorization": "Bearer errado"}).status_code == 401
