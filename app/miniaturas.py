"""Miniaturas do desenho da peça (prancha lida ou PDF do Autodoc já guardado no servidor).

- "p": só a peça (card do Planejar). Recorte pela geometria: some texto, moldura e divisões da folha; os traços
  próximos viram grupos; fica o maior grupo que não é tabela nem carimbo (pouco texto dentro).
- "m": folha inteira pequena; "g": folha inteira grande (ampliação).

Tudo roda num processo separado, uma miniatura por vez, para nunca prender o app; o resultado fica em disco (WEBP)
e só é refeito se o PDF mudar. Some quando o PDF de origem sai (peça toda fabricada, ver autodoc.limpar_arquivos).
"""
from __future__ import annotations

import os
import re
import threading
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .db import DATA_DIR

DIR = DATA_DIR / "miniaturas"
LARGURA = {"m": 520, "g": 2600, "p": 560}
QUALIDADE = {"m": 62, "g": 72, "p": 70}
VERSAO_RECORTE = "6"    # muda quando a regra do recorte muda: as miniaturas da peça são refeitas
_pool: ProcessPoolExecutor | None = None
_trava = threading.Lock()


def _nome(rel: str, t: str, clip: list | None = None) -> str:
    suf = {"p": VERSAO_RECORTE, "g": "2"}.get(t, "")     # g2: folha inteira, sem cortar a margem
    if t == "p" and clip:
        suf = "e" + "_".join(f"{v:.3f}"[2:] for v in clip)   # enquadramento escolhido pelo PCP
    return re.sub(r"[^\w.-]+", "_", rel)[-150:] + f"__{t}{suf}.webp"


def assinatura(clip: list | None) -> str:
    """Versão da miniatura da peça para o navegador (muda quando o enquadramento muda)."""
    return ("e" + "_".join(f"{v:.3f}"[2:] for v in clip)) if clip else VERSAO_RECORTE


def recorte_geo(pg, largura: int = 900):
    """Retângulo da peça na folha (coordenadas do PDF) ou None."""
    import numpy as np
    import pymupdf
    W, H = pg.rect.width, pg.rect.height
    z = largura / W
    pix = pg.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False, colorspace=pymupdf.csGRAY)
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, :pix.width]
    tinta = a < 200
    palavras = [pymupdf.Rect(w[:4]) for w in pg.get_text("words")]
    imagens = [pymupdf.Rect(b[:4]) for b in pg.get_text("blocks") if b[6] == 1]   # logo: fora
    h_, w_ = tinta.shape
    for r in palavras + imagens:
        y0, y1 = max(0, int(r.y0 * z) - 1), min(h_, int(r.y1 * z) + 2)
        x0, x1 = max(0, int(r.x0 * z) - 1), min(w_, int(r.x1 * z) + 2)
        tinta[y0:y1, x0:x1] = False
    tinta[tinta.mean(axis=1) > 0.7, :] = False           # linhas que cruzam a folha: moldura e divisões
    tinta[:, tinta.mean(axis=0) > 0.7] = False
    b = 6                                                # grade grossa: cada célula = 6 px
    gh, gw = h_ // b, w_ // b
    c = tinta[:gh * b, :gw * b].reshape(gh, b, gw, b).any(axis=(1, 3))
    d = c.copy()                                         # junta traços vizinhos (1 célula)
    d[1:, :] |= c[:-1, :]
    d[:-1, :] |= c[1:, :]
    d[:, 1:] |= c[:, :-1]
    d[:, :-1] |= c[:, 1:]
    rot = np.zeros(d.shape, dtype=np.int32)              # grupos conectados na grade grossa
    caixas = []
    ys, xs = np.nonzero(d)
    for y, x in zip(ys.tolist(), xs.tolist()):
        if rot[y, x]:
            continue
        n = len(caixas) + 1
        rot[y, x] = n
        pilha = [(y, x)]
        y0 = y1 = y
        x0 = x1 = x
        while pilha:
            cy, cx = pilha.pop()
            y0, y1, x0, x1 = min(y0, cy), max(y1, cy), min(x0, cx), max(x1, cx)
            for ny, nx in ((cy + 1, cx), (cy - 1, cx), (cy, cx + 1), (cy, cx - 1)):
                if 0 <= ny < gh and 0 <= nx < gw and d[ny, nx] and not rot[ny, nx]:
                    rot[ny, nx] = n
                    pilha.append((ny, nx))
        k = b / z
        caixas.append(pymupdf.Rect(x0 * k, y0 * k, (x1 + 1) * k, (y1 + 1) * k))
    melhor, nota_m = None, 0.0
    for r in caixas:
        if r.width > 0.85 * W or r.height > 0.85 * H or r.width * r.height < 0.003 * W * H:
            continue
        dentro = [t for t in palavras if r.contains(pymupdf.Point((t.x0 + t.x1) / 2, (t.y0 + t.y1) / 2))]
        if len(dentro) > 60 or sum(t.width * t.height for t in dentro) > 0.10 * r.width * r.height:
            continue                                     # tabela, carimbo, lista de ferros
        nota = r.width * r.height
        if nota > nota_m:
            melhor, nota_m = r, nota
    if not melhor:
        return None
    m = 0.03 * max(melhor.width, melhor.height)
    return (melhor + (-m, -m, m, m)) & pg.rect


def _renderizar(pdf: str, out: str, t: str, norm: list | None = None) -> bool:
    """Roda no processo separado: gera o WEBP. norm: enquadramento [x0, y0, x1, y1] em fração da folha."""
    import pymupdf
    from PIL import Image, ImageOps
    with pymupdf.open(pdf) as doc:
        pg = doc[0]
        clip = None
        if t == "p" and norm:
            R = pg.rect
            clip = pymupdf.Rect(R.x0 + norm[0] * R.width, R.y0 + norm[1] * R.height, R.x0 + norm[2] * R.width, R.y0 + norm[3] * R.height) & R
        elif t == "p":
            try:
                clip = recorte_geo(pg)
            except Exception:   # noqa: BLE001  prancha estranha: fica a folha inteira
                clip = None
        area = clip or pg.rect
        z = min(LARGURA[t] * 1.15 / max(area.width, 1), 12.0)   # um pouco a mais: a margem branca sai no corte
        pix = pg.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False, clip=clip)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    caixa = ImageOps.invert(img.convert("L")).point(lambda v: 255 if v > 24 else 0).getbbox() if t != "g" else None
    if caixa:                       # a grande fica com a folha inteira: o enquadramento é medido nela
        m = 6
        img = img.crop((max(0, caixa[0] - m), max(0, caixa[1] - m), min(img.width, caixa[2] + m), min(img.height, caixa[3] + m)))
    if img.width > LARGURA[t]:
        img = img.resize((LARGURA[t], max(1, round(img.height * LARGURA[t] / img.width))), Image.LANCZOS)
    tmp = out + ".tmp"
    img.save(tmp, "WEBP", quality=QUALIDADE[t], method=4)
    os.replace(tmp, out)
    return True


def _iniciar():
    try:
        os.nice(10)          # o processo das miniaturas cede a CPU para o app
    except Exception:   # noqa: BLE001
        pass


def _executor() -> ProcessPoolExecutor:
    global _pool
    with _trava:
        if _pool is None:
            import multiprocessing as mp
            _pool = ProcessPoolExecutor(max_workers=1, mp_context=mp.get_context("spawn"), initializer=_iniciar)
        return _pool


def gerar(rel: str, t: str = "m", clip: list | None = None) -> Path | None:
    """Caminho da miniatura do PDF (relativo a DATA_DIR); cria se ainda não existe ou se o PDF mudou.
    clip: enquadramento da peça escolhido pelo PCP (fração da folha); sem ele, recorte automático."""
    global _pool
    t = t if t in LARGURA else "m"
    pdf = DATA_DIR / rel
    if not rel or not pdf.exists():
        return None
    DIR.mkdir(parents=True, exist_ok=True)
    clip = clip if t == "p" else None
    out = DIR / _nome(rel, t, clip)
    if out.exists() and out.stat().st_mtime >= pdf.stat().st_mtime:
        return out
    if os.environ.get("MINIATURA_NO_PROCESSO"):          # testes
        _renderizar(str(pdf), str(out), t, clip)
    else:
        try:
            _executor().submit(_renderizar, str(pdf), str(out), t, clip).result(timeout=90)
        except Exception:   # noqa: BLE001  processo caiu ou demorou: recria na próxima
            with _trava:
                if _pool is not None:
                    _pool.shutdown(wait=False, cancel_futures=True)
                _pool = None
            raise
    return out if out.exists() else None


def limpar(manter: set[str]) -> int:
    """Apaga miniaturas de PDFs que não estão mais guardados. Devolve bytes liberados."""
    if not DIR.exists():
        return 0
    vivos = {_nome(r, t) for r in manter for t in LARGURA}
    pref = {re.sub(r"[^\w.-]+", "_", r)[-150:] + "__pe" for r in manter}     # enquadradas pelo PCP
    livres = 0
    for p in DIR.iterdir():
        if p.is_file() and p.name not in vivos and not any(p.name.startswith(x) for x in pref):
            livres += p.stat().st_size
            p.unlink()
    return livres


# ---------------------------------------------------------------- enquadramento do card escolhido pelo PCP
def chave_fonte(tipo: str, oid: int) -> str:
    return f"{tipo}{oid}"


def chave_tipo(obra_id: int, produto: str) -> str:
    return f"o{obra_id}|{(produto or '').strip().upper()}"


def enquadramento(enq: dict, tipo: str, oid: int, obra_id: int | None, produto: str | None) -> list | None:
    """O da própria prancha; senão o do tipo de peça na obra; senão nenhum (automático)."""
    return enq.get(chave_fonte(tipo, oid)) or (enq.get(chave_tipo(obra_id, produto)) if obra_id and produto else None)
