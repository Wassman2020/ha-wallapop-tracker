"""Búsqueda de anuncios similares por contexto (sin coincidencia exacta).

A partir de un título/descripción genera varias consultas cada vez más
amplias, junta los resultados y los puntúa por parecido de palabras,
dando más peso a números (tallas, edades, capacidades) y al modelo.
"""
import re
import statistics

import db as D

EXTRA_STOP = {"anos", "ano", "talla", "tallas", "marca", "modelo", "unidad", "unidades",
              "pack", "lote", "juego", "set", "x"}


def tokens(text):
    out = []
    for t in re.findall(r"[a-z0-9]+", D.norm(text)):
        if len(t) < 2 and not t.isdigit():
            continue
        if t in D.STOP:
            continue
        out.append(t)
    return out


def weight(t):
    if t.isdigit():
        return 1.5          # talla / edad / medida
    if re.search(r"\d", t) and re.search(r"[a-z]", t):
        return 2.0          # código de modelo
    if t in EXTRA_STOP:
        return 0.3
    return 1.0


def queries(title, max_q=4):
    """Consultas de más concreta a más amplia, sin repetir."""
    toks = [t for t in dict.fromkeys(tokens(title)) if t not in EXTRA_STOP]
    words = [t for t in toks if not t.isdigit()]
    nums = [t for t in toks if t.isdigit()]
    cand = []
    if words:
        cand.append(" ".join(words[:5] + nums[:2]))
        cand.append(" ".join(words[:4]))
        # quitar una palabra cada vez (p. ej. la marca)
        for i in range(min(4, len(words))):
            rest = words[:i] + words[i + 1:5]
            if len(rest) >= 2:
                cand.append(" ".join(rest))
        if len(words) >= 2:
            cand.append(" ".join(words[:2]))
    seen, out = set(), []
    for q in cand:
        if q and q not in seen:
            seen.add(q)
            out.append(q)
    return out[:max_q]


def score(ref_tokens, item):
    ref = set(ref_tokens)
    if not ref:
        return 0.0
    got = set(tokens(item.get("title", "") + " " + (item.get("description") or "")))
    total = sum(weight(t) for t in ref)
    hit = sum(weight(t) for t in ref if t in got)
    # bonus si el título (no solo la descripción) contiene las palabras
    title_hit = sum(1 for t in ref if t in set(tokens(item.get("title", "")))) / len(ref)
    return round(min(1.0, hit / total * 0.85 + title_hit * 0.15), 3)


def weighted_median(pairs):
    pairs = sorted((p, w) for p, w in pairs if p is not None and w > 0)
    if not pairs:
        return None
    half = sum(w for _, w in pairs) / 2
    acc = 0
    for p, w in pairs:
        acc += w
        if acc >= half:
            return p
    return pairs[-1][0]


async def find_similar(client, text, exclude_ids=(), shippable=None, min_score=0.45,
                       limit=40):
    ref = tokens(text)
    qs = queries(text)
    found = {}
    for q in qs:
        try:
            items = await client.search({"keywords": q}, max_pages=1)
        except Exception as e:  # noqa: BLE001
            if found:
                break
            raise e
        for it in items:
            if it["id"] in exclude_ids or it["id"] in found:
                continue
            it["score"] = score(ref, it)
            it["query"] = q
            found[it["id"]] = it
    res = [i for i in found.values() if i["score"] >= min_score and i["price"] is not None]
    if shippable is not None:
        res = [i for i in res if i.get("shippable") is None or i["shippable"] == shippable]
    res.sort(key=lambda i: (-i["score"], i["price"]))
    res = res[:limit]
    prices = [i["price"] for i in res]
    est = None
    if prices:
        top = [i for i in res if i["score"] >= 0.65] or res
        tp = sorted(i["price"] for i in top)
        est = {
            "estimate": round(weighted_median([(i["price"], i["score"] ** 2) for i in top])),
            "low": tp[len(tp) // 4] if len(tp) >= 4 else tp[0],
            "high": tp[(3 * len(tp)) // 4] if len(tp) >= 4 else tp[-1],
            "n_top": len(top),
            "median_all": round(statistics.median(prices), 2),
        }
    for i in res:
        i.pop("description", None)
    return {"text": text, "queries": qs, "results": res, "estimate": est,
            "n": len(res), "shippable": shippable}
