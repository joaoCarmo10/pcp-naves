"""Miniaturas do desenho da peça (prancha lida ou PDF do Autodoc já guardado no servidor).

Geradas na hora em que alguém abre, uma vez só, e guardadas em disco: "m" (card, ~520 px) e "g" (ampliada, ~2600 px),
em WEBP, sem a margem branca. Duas gerações por vez no máximo, para não pesar no servidor. Somem quando o PDF de
origem sai (peça toda fabricada, ver autodoc.limpar_arquivos).
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

from .db import DATA_DIR

DIR = DATA_DIR / "miniaturas"
LARGURA = {"m": 520, "g": 2600, "p": 560}
QUALIDADE = {"m": 62, "g": 72, "p": 70}
VERSAO_RECORTE = "4"    # muda quando a regra do recorte muda: as miniaturas da peça são refeitas

# títulos das vistas na prancha, na ordem de preferência para mostrar a peça
_VISTAS = [r"VISTA\s+LATERAL", r"VISTA\s+FRONTAL", r"ELEVA[CÇ][AÃ]O", r"VISTA\s+[A-Z]\b", r"FORMA\b(?!.*ARMA)", r"FACE\s+[A-Z1-9]",
           r"VISTA\s+SUPERIOR", r"PLANTA\b(?!.*LOCA)", r"VISTA\b"]
_TITULO = re.compile(r"^(VISTA|CORTE|DETALHE|ELEVA|PLANTA|FORMA|F[OÔ]RMA|GABARITO|TABELA|RESUMO|SOLDA|CONSOLO|ARMA|SE[CÇ][AÃ]O|FACE|"
                     r"ESQUEMA|POSI[CÇ][AÃ]O|LISTA|QUADRO|NOTAS?|LEGENDA|ELAST|NEOPRENE|INSERT|ALÇA|AL[CÇ]A)", re.I)
_sem = threading.Semaphore(2)


def _nome(rel: str, t: str) -> str:
    return re.sub(r"[^\w.-]+", "_", rel)[-150:] + f"__{t}{VERSAO_RECORTE if t == 'p' else ''}.webp"


def recorte_geo(pg, largura: int = 900):
    """Retângulo da peça na prancha pela geometria: apaga textos e linhas longas (moldura, divisões), junta os traços
    próximos em grupos e fica com o maior grupo que não é tabela nem carimbo (pouco texto dentro). None: não achou."""
    import pymupdf
    from PIL import Image, ImageDraw, ImageFilter
    W, H = pg.rect.width, pg.rect.height
    z = largura / W
    pix = pg.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False, colorspace=pymupdf.csGRAY)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    d = ImageDraw.Draw(img)
    textos = []
    for b in pg.get_text("dict")["blocks"]:
        if b.get("type") == 1:          # imagem embutida (logo): fora
            r = pymupdf.Rect(b["bbox"])
            d.rectangle([r.x0 * z, r.y0 * z, r.x1 * z, r.y1 * z], fill=255)
            continue
        for ln in b.get("lines", []):
            r = pymupdf.Rect(ln["bbox"])
            textos.append(r)
            d.rectangle([r.x0 * z - 1, r.y0 * z - 1, r.x1 * z + 1, r.y1 * z + 1], fill=255)
    for dr in pg.get_drawings():        # linhas longas: moldura e divisões da folha
        for it in dr.get("items", []):
            if it[0] == "l":
                a, b_ = it[1], it[2]
                if abs(a.y - b_.y) < 1 and abs(a.x - b_.x) > 0.45 * W or abs(a.x - b_.x) < 1 and abs(a.y - b_.y) > 0.45 * H:
                    d.line([a.x * z, a.y * z, b_.x * z, b_.y * z], fill=255, width=3)
            elif it[0] == "re":
                r = it[1]
                if r.width > 0.6 * W or r.height > 0.6 * H:
                    d.rectangle([r.x0 * z, r.y0 * z, r.x1 * z, r.y1 * z], outline=255, width=3)
    tinta = img.point(lambda v: 255 if v < 200 else 0)
    tinta = tinta.filter(ImageFilter.MaxFilter(9))          # junta traços vizinhos da mesma vista
    passo = 3
    g = tinta.resize((tinta.width // passo, tinta.height // passo), Image.BOX).point(lambda v: 1 if v > 20 else 0)
    gw, gh = g.size
    px = g.load()
    visto = bytearray(gw * gh)
    comps = []
    for y in range(gh):
        for x in range(gw):
            if not px[x, y] or visto[y * gw + x]:
                continue
            pilha = [(x, y)]
            visto[y * gw + x] = 1
            x0 = x1 = x
            y0 = y1 = y
            n = 0
            while pilha:
                cx, cy = pilha.pop()
                n += 1
                x0, x1, y0, y1 = min(x0, cx), max(x1, cx), min(y0, cy), max(y1, cy)
                for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                    if 0 <= nx < gw and 0 <= ny < gh and px[nx, ny] and not visto[ny * gw + nx]:
                        visto[ny * gw + nx] = 1
                        pilha.append((nx, ny))
            k = passo / z
            comps.append((pymupdf.Rect(x0 * k, y0 * k, (x1 + 1) * k, (y1 + 1) * k), n))
    melhor, nota_m = None, 0.0
    for r, n in comps:
        if r.width > 0.85 * W or r.height > 0.85 * H or r.width * r.height < 0.002 * W * H:
            continue
        dentro = [t for t in textos if r.contains(pymupdf.Point((t.x0 + t.x1) / 2, (t.y0 + t.y1) / 2))]
        area_txt = sum(t.width * t.height for t in dentro)
        if area_txt > 0.10 * r.width * r.height or len(dentro) > 40:     # tabela, carimbo, lista de ferros
            continue
        nota = r.width * r.height
        if nota > nota_m:
            melhor, nota_m = r, nota
    if not melhor:
        return None
    m = 0.02 * max(melhor.width, melhor.height)
    return (melhor + (-m, -m, m, m)) & pg.rect


def recorte(pg) -> "object | None":
    """Retângulo da vista principal da peça na prancha (vista lateral/frontal/elevação...), pelo título da vista:
    vai do título até o próximo título abaixo na mesma coluna, e até o próximo título à direita. None: não achou."""
    import pymupdf
    spans = []
    for b in pg.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            t = " ".join(s_["text"] for s_ in ln["spans"]).strip()
            if t:
                spans.append((t.upper(), pymupdf.Rect(ln["bbox"])))
    tits = [(t, r) for t, r in spans if _TITULO.match(t) and len(t) <= 60]
    if not tits:
        return None
    esc = None
    for pad in _VISTAS:
        cand = [(t, r) for t, r in tits if re.match(pad, t)]
        if cand:
            esc = min(cand, key=lambda x: (x[1].y0, x[1].x0))
            break
    if not esc:
        return None
    W, H = pg.rect.width, pg.rect.height
    h = esc[1]
    y0 = h.y1 + 1
    abaixo = [r.y0 for t, r in tits if r.y0 > h.y1 + 2 and abs(r.x0 - h.x0) < 0.12 * W]
    y1 = min(abaixo) - 2 if abaixo else H * 0.97
    direita = [r.x0 for t, r in tits if r.x0 > h.x0 + 0.06 * W and r.y0 < y1]
    x1 = min(direita) - 4 if direita else W * 0.98
    x0 = max(0, h.x0 - 0.02 * W)
    clip = pymupdf.Rect(x0, y0, x1, y1) & pg.rect
    if clip.width < 0.04 * W or clip.height < 0.02 * H:
        return None
    return clip


def gerar(rel: str, t: str = "m", alg: str = "geo") -> Path | None:
    """Caminho da miniatura do PDF (relativo a DATA_DIR); cria se ainda não existe ou se o PDF mudou."""
    import pymupdf
    from PIL import Image, ImageOps
    t = t if t in LARGURA else "m"
    pdf = DATA_DIR / rel
    if not rel or not pdf.exists():
        return None
    DIR.mkdir(parents=True, exist_ok=True)
    out = DIR / _nome(rel, t)
    if t == "p" and alg != "geo":
        out = DIR / _nome(rel, t).replace(".webp", f"_{alg}.webp")
    if out.exists() and out.stat().st_mtime >= pdf.stat().st_mtime:
        return out
    with _sem:
        if out.exists() and out.stat().st_mtime >= pdf.stat().st_mtime:
            return out
        with pymupdf.open(pdf) as doc:
            pg = doc[0]
            clip = None
            if t == "p":
                try:
                    clip = recorte_geo(pg) if alg == "geo" else recorte(pg)
                except Exception:   # noqa: BLE001  prancha estranha: fica a folha inteira
                    clip = None
            area = clip or pg.rect
            larg = max(area.width, 1)
            z = min(LARGURA[t] * 1.15 / larg, 12.0)     # um pouco a mais: a margem branca sai no corte
            pix = pg.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False, clip=clip)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        caixa = ImageOps.invert(img.convert("L")).point(lambda v: 255 if v > 24 else 0).getbbox()
        if caixa:
            m = 6
            img = img.crop((max(0, caixa[0] - m), max(0, caixa[1] - m), min(img.width, caixa[2] + m), min(img.height, caixa[3] + m)))
        if img.width > LARGURA[t]:
            img = img.resize((LARGURA[t], max(1, round(img.height * LARGURA[t] / img.width))), Image.LANCZOS)
        tmp = out.with_suffix(".tmp")
        img.save(tmp, "WEBP", quality=QUALIDADE[t], method=4)
        tmp.replace(out)
    return out


def limpar(manter: set[str]) -> int:
    """Apaga miniaturas de PDFs que não estão mais guardados. Devolve bytes liberados."""
    if not DIR.exists():
        return 0
    vivos = {_nome(r, t) for r in manter for t in LARGURA}
    livres = 0
    for p in DIR.iterdir():
        if p.is_file() and p.name not in vivos:
            livres += p.stat().st_size
            p.unlink()
    return livres
