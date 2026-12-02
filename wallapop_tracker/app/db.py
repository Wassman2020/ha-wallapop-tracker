import sqlite3
import statistics
import time
import unicodedata

SCHEMA = """
CREATE TABLE IF NOT EXISTS searches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  keywords TEXT NOT NULL,
  min_price REAL, max_price REAL, distance_km INTEGER,
  include_words TEXT DEFAULT '', exclude_words TEXT DEFAULT '',
  extra_params TEXT DEFAULT '', alert_below REAL, shipping TEXT DEFAULT 'any',
  active INTEGER DEFAULT 1,
  last_run_at REAL, last_count INTEGER, last_error TEXT,
  created_at REAL
);
CREATE TABLE IF NOT EXISTS listings (
  id TEXT PRIMARY KEY,
  title TEXT, price REAL, currency TEXT, url TEXT, image TEXT, city TEXT, user_id TEXT,
  status TEXT,               -- active | reserved | sold | gone
  first_seen REAL, last_seen REAL, status_changed_at REAL,
  first_price REAL,
  watched INTEGER DEFAULT 0, mine INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0,
  my_search_id INTEGER, shippable INTEGER, distance_km REAL
);
CREATE TABLE IF NOT EXISTS listing_search (
  listing_id TEXT, search_id INTEGER, first_seen REAL, last_seen REAL,
  PRIMARY KEY (listing_id, search_id)
);
CREATE TABLE IF NOT EXISTS price_history (listing_id TEXT, price REAL, ts REAL);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, listing_id TEXT, type TEXT,
  old TEXT, new TEXT, ts REAL
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, started REAL, finished REAL,
  requests INTEGER, message TEXT
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS similar_cache (listing_id TEXT PRIMARY KEY, ts REAL, data TEXT);
CREATE INDEX IF NOT EXISTS ix_ls_search ON listing_search(search_id);
CREATE INDEX IF NOT EXISTS ix_ev_ts ON events(ts);
CREATE INDEX IF NOT EXISTS ix_ph ON price_history(listing_id);
"""

ACTIVE = ("active", "reserved")
DAY = 86400


def connect(path):
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()
    return conn


MIGRATIONS = {
    "searches": {"shipping": "TEXT DEFAULT 'any'"},
    "listings": {"shippable": "INTEGER", "distance_km": "REAL", "manual_sold": "INTEGER DEFAULT 0",
                 "last_checked": "REAL"},
}


def _migrate(conn):
    for table, cols in MIGRATIONS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for col, typ in cols.items():
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")


def norm(s):
    s = unicodedata.normalize("NFKD", (s or "").lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def words(s):
    return [w.strip() for w in norm(s).split(",") if w.strip()]


def compact(s):
    """'G5-B1', 'g5 b1' y 'G5B1' se consideran iguales."""
    return "".join(ch for ch in norm(s) if ch.isalnum())


def filter_reason(item, s):
    """None si el anuncio pasa los filtros; si no, el motivo."""
    title = compact(item.get("title"))
    full = title + compact(item.get("description"))
    for w in words(s.get("include_words")):
        if compact(w) not in full:
            return f"no contiene «{w}»"
    for w in words(s.get("exclude_words")):
        if compact(w) in title:
            return f"título contiene «{w}»"
    ship = s.get("shipping") or "any"
    if ship != "any" and item.get("shippable") is not None \
            and item["shippable"] != (ship == "yes"):
        return "con envío" if item["shippable"] else "sin envío"
    return None


def passes_filters(item, s):
    return filter_reason(item, s) is None


# ---------- settings ----------
def get_setting(c, k, default=None):
    r = c.execute("SELECT value FROM settings WHERE key=?", (k,)).fetchone()
    return r["value"] if r else default


def set_setting(c, k, v):
    c.execute("INSERT INTO settings(key,value) VALUES(?,?) "
              "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
    c.commit()


# ---------- searches ----------
SEARCH_FIELDS = ("name", "keywords", "min_price", "max_price", "distance_km",
                 "include_words", "exclude_words", "extra_params", "alert_below", "active", "shipping")


def _clean_search(d):
    out = {}
    for f in SEARCH_FIELDS:
        if f not in d:
            continue
        v = d[f]
        if f in ("min_price", "max_price", "alert_below"):
            v = float(v) if v not in (None, "") else None
        elif f == "distance_km":
            v = int(v) if v not in (None, "", 0, "0") else None
        elif f == "active":
            v = 1 if v else 0
        elif f == "shipping":
            v = v if v in ("any", "yes", "no") else "any"
        else:
            v = (v or "").strip()
        out[f] = v
    return out


def create_search(c, d):
    d = _clean_search(d)
    if not d.get("keywords"):
        raise ValueError("Faltan palabras clave")
    d.setdefault("name", d["keywords"])
    d["name"] = d["name"] or d["keywords"]
    d["created_at"] = time.time()
    cols = ",".join(d)
    cur = c.execute(f"INSERT INTO searches({cols}) VALUES({','.join('?' * len(d))})",
                    tuple(d.values()))
    c.commit()
    return cur.lastrowid


def update_search(c, sid, d):
    d = _clean_search(d)
    if d:
        c.execute(f"UPDATE searches SET {','.join(k + '=?' for k in d)} WHERE id=?",
                  (*d.values(), sid))
        c.commit()


def delete_search(c, sid):
    c.execute("DELETE FROM searches WHERE id=?", (sid,))
    c.execute("DELETE FROM listing_search WHERE search_id=?", (sid,))
    c.execute("UPDATE listings SET my_search_id=NULL WHERE my_search_id=?", (sid,))
    c.commit()


def searches(c, only_active=False):
    q = "SELECT * FROM searches" + (" WHERE active=1" if only_active else "") + " ORDER BY id"
    return [dict(r) for r in c.execute(q)]


def get_search(c, sid):
    r = c.execute("SELECT * FROM searches WHERE id=?", (sid,)).fetchone()
    return dict(r) if r else None


def mark_search_run(c, sid, ts, count, error=None):
    c.execute("UPDATE searches SET last_run_at=?, last_count=?, last_error=? WHERE id=?",
              (ts, count, error, sid))
    c.commit()


def search_error(c, sid, error):
    c.execute("UPDATE searches SET last_error=? WHERE id=?", (error, sid))
    c.commit()


# ---------- listings ----------
def _event(c, lid, typ, old, new, ts):
    c.execute("INSERT INTO events(listing_id,type,old,new,ts) VALUES(?,?,?,?,?)",
              (lid, typ, None if old is None else str(old), None if new is None else str(new), ts))
    return {"listing_id": lid, "type": typ, "old": old, "new": new}


def status_of(it):
    if it.get("sold"):
        return "sold"
    if it.get("gone"):
        return "gone"
    if it.get("reserved"):
        return "reserved"
    return "active"


def _b(v):
    return None if v is None else (1 if v else 0)


SHIP_SQL = " AND (? = 'any' OR l.shippable IS NULL OR l.shippable = (? = 'yes'))"


def upsert_listing(c, it, ts, mine=False):
    """Inserta/actualiza un anuncio. Devuelve (eventos, es_nuevo)."""
    row = c.execute("SELECT * FROM listings WHERE id=?", (it["id"],)).fetchone()
    status = status_of(it)
    evs = []
    if row is None:
        c.execute(
            "INSERT INTO listings(id,title,price,currency,url,image,city,user_id,status,"
            "first_seen,last_seen,status_changed_at,first_price,mine,shippable,distance_km) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (it["id"], it["title"], it["price"], it["currency"], it["url"], it["image"],
             it["city"], it["user_id"], status, ts, ts, ts, it["price"], 1 if mine else 0,
             _b(it.get("shippable")), it.get("distance_km")))
        if it["price"] is not None:
            c.execute("INSERT INTO price_history VALUES(?,?,?)", (it["id"], it["price"], ts))
        evs.append(_event(c, it["id"], "new", None, it["price"], ts))
        return evs, True
    if it["price"] is not None and row["price"] is not None and abs(it["price"] - row["price"]) > 0.001:
        c.execute("INSERT INTO price_history VALUES(?,?,?)", (it["id"], it["price"], ts))
        evs.append(_event(c, it["id"], "price", row["price"], it["price"], ts))
    changed_at = row["status_changed_at"]
    if row["manual_sold"] and status in ACTIVE:
        status = "sold"  # lo marcaste tú como vendido: no lo reactivamos
    if row["status"] != status:
        typ = "reappeared" if row["status"] in ("sold", "gone") and status in ACTIVE else status
        evs.append(_event(c, it["id"], typ, row["status"], status, ts))
        changed_at = ts
    c.execute(
        "UPDATE listings SET title=?, price=COALESCE(?,price), url=COALESCE(?,url), "
        "image=COALESCE(?,image), city=COALESCE(?,city), user_id=COALESCE(?,user_id), "
        "status=?, last_seen=?, status_changed_at=?, mine=MAX(mine,?), "
        "shippable=COALESCE(?,shippable), distance_km=COALESCE(?,distance_km) WHERE id=?",
        (it["title"] or row["title"], it["price"], it["url"], it["image"], it["city"],
         it["user_id"], status, ts, changed_at, 1 if mine else 0,
         _b(it.get("shippable")), it.get("distance_km"), it["id"]))
    return evs, False


def mark_sold(c, lid, ts, sold=True):
    row = c.execute("SELECT status, status_changed_at FROM listings WHERE id=?", (lid,)).fetchone()
    if not row:
        return
    if sold:
        when = row["status_changed_at"] if row["status"] in ("gone", "sold") else ts
        c.execute("UPDATE listings SET status='sold', manual_sold=1, status_changed_at=? WHERE id=?",
                  (when, lid))
        if row["status"] != "sold":
            _event(c, lid, "sold", row["status"], "sold", ts)
    else:  # deshacer
        c.execute("UPDATE listings SET status='active', manual_sold=0, status_changed_at=? WHERE id=?",
                  (ts, lid))
        _event(c, lid, "active", row["status"], "active", ts)
    c.commit()


def mine_active(c):
    return [r["id"] for r in c.execute(
        "SELECT id FROM listings WHERE mine=1 AND status IN ('active','reserved') AND manual_sold=0")]


def set_gone(c, lid, ts):
    row = c.execute("SELECT status FROM listings WHERE id=?", (lid,)).fetchone()
    if row and row["status"] not in ("gone", "sold"):
        c.execute("UPDATE listings SET status='gone', status_changed_at=? WHERE id=?", (ts, lid))
        return [_event(c, lid, "gone", row["status"], "gone", ts)]
    return []


def link(c, lid, sid, ts):
    c.execute("INSERT INTO listing_search VALUES(?,?,?,?) ON CONFLICT(listing_id,search_id) "
              "DO UPDATE SET last_seen=excluded.last_seen", (lid, sid, ts, ts))


RECHECK_H = 12


def missing_for_search(c, sid, before):
    """Anuncios que han dejado de salir en la búsqueda. Se consultan una vez al
    salir; si siguen activos, no se vuelven a consultar hasta pasadas 12 h."""
    q = ("SELECT l.id FROM listings l JOIN listing_search ls ON ls.listing_id=l.id "
         "WHERE ls.search_id=? AND ls.last_seen<? AND l.status IN ('active','reserved') "
         "AND l.last_seen<? AND (l.last_checked IS NULL OR l.last_checked<ls.last_seen "
         "OR l.last_checked<?)")
    return [r["id"] for r in c.execute(q, (sid, before, before, before - RECHECK_H * 3600))]


def checked(c, lid, ts):
    c.execute("UPDATE listings SET last_checked=? WHERE id=?", (ts, lid))


def missing_mine(c, before):
    return [r["id"] for r in c.execute(
        "SELECT id FROM listings WHERE mine=1 AND last_seen<? AND status IN ('active','reserved')",
        (before,))]


def watched_to_check(c, before):
    return [r["id"] for r in c.execute(
        "SELECT id FROM listings WHERE watched=1 AND last_seen<? AND status IN ('active','reserved')",
        (before,))]


def set_flag(c, lid, flag, value):
    assert flag in ("watched", "hidden")
    c.execute(f"UPDATE listings SET {flag}=? WHERE id=?", (1 if value else 0, lid))
    c.commit()


def assign_search(c, lid, sid):
    c.execute("UPDATE listings SET my_search_id=? WHERE id=?", (sid, lid))
    c.commit()


def get_listing(c, lid):
    r = c.execute("SELECT * FROM listings WHERE id=?", (lid,)).fetchone()
    return dict(r) if r else None


def history(c, lid):
    return [dict(r) for r in c.execute(
        "SELECT price, ts FROM price_history WHERE listing_id=? ORDER BY ts", (lid,))]


def is_flagged(c, lid):
    r = c.execute("SELECT watched, mine, title, price, url FROM listings WHERE id=?",
                  (lid,)).fetchone()
    return dict(r) if r else None


# ---------- stats ----------
def _q(vals, p):
    if not vals:
        return None
    vals = sorted(vals)
    k = (len(vals) - 1) * p
    f = int(k)
    return round(vals[f] + (vals[min(f + 1, len(vals) - 1)] - vals[f]) * (k - f), 2)


def _summary(vals):
    if not vals:
        return {"n": 0}
    return {"n": len(vals), "min": min(vals), "p25": _q(vals, .25),
            "median": round(statistics.median(vals), 2), "p75": _q(vals, .75), "max": max(vals)}


def active_listings(c, s):
    if not s.get("last_run_at"):
        return []
    q = ("SELECT l.* FROM listings l JOIN listing_search ls ON ls.listing_id=l.id "
         "WHERE ls.search_id=? AND l.status IN ('active','reserved') AND (ls.last_seen>=? "
         "OR (l.last_checked>=? AND l.last_checked>=ls.last_seen))"
         + SHIP_SQL + " ORDER BY l.price")
    sh = s.get("shipping") or "any"
    window = time.time() - (RECHECK_H + 1) * 3600
    return [dict(r) for r in c.execute(q, (s["id"], s["last_run_at"] - 1, window, sh, sh))]


def disappeared_listings(c, s, days=30):
    """Anuncios de la búsqueda que han desaparecido + mis ventas confirmadas
    asociadas a esa búsqueda (un dato real de "a este precio se vende")."""
    since = time.time() - days * DAY
    sh = s.get("shipping") or "any"
    q = ("SELECT l.* FROM listings l JOIN listing_search ls ON ls.listing_id=l.id "
         "WHERE ls.search_id=? AND l.status IN ('sold','gone') AND l.status_changed_at>=?"
         + SHIP_SQL + " AND l.mine=0")
    rows = [dict(r) for r in c.execute(q, (s["id"], since, sh, sh))]
    q2 = ("SELECT l.* FROM listings l WHERE l.mine=1 AND l.my_search_id=? AND l.status='sold' "
          "AND l.status_changed_at>=?" + SHIP_SQL)
    rows += [dict(r) for r in c.execute(q2, (s["id"], since, sh, sh))]
    rows.sort(key=lambda r: r["status_changed_at"] or 0, reverse=True)
    return rows


def search_stats(c, s, days=30):
    act = [l for l in active_listings(c, s) if not l["hidden"]]
    gone = [l for l in disappeared_listings(c, s, days) if not l["hidden"]]
    prices_act = [l["price"] for l in act if l["price"] is not None and not l["mine"]]
    prices_gone = [l["price"] for l in gone if l["price"] is not None]
    dom = [(l["status_changed_at"] - l["first_seen"]) / DAY for l in gone
           if l["first_seen"] and l["status_changed_at"]]
    a, g = _summary(prices_act), _summary(prices_gone)
    if g["n"] >= 3:
        rec = {"low": g["p25"], "high": g["median"], "basis": "desaparecidos"}
    elif a["n"] >= 3:
        rec = {"low": a["p25"], "high": a["median"], "basis": "activos"}
    else:
        rec = None
    return {
        "active": a,
        "reserved": sum(1 for l in act if l["status"] == "reserved"),
        "gone": g,
        "sold_flagged": sum(1 for l in gone if l["status"] == "sold"),
        "days_on_market": round(statistics.median(dom), 1) if dom else None,
        "recommended": rec,
        "window_days": days,
    }


def percentile_in(price, prices):
    if price is None or not prices:
        return None
    cheaper = sum(1 for p in prices if p < price)
    return round(100 * cheaper / len(prices))


def compare_mode(r, same):
    """'yes'/'no' = solo anuncios con/sin envío como el mío; 'any' = todos."""
    if not same or r.get("shippable") is None:
        return "any"
    return "yes" if r["shippable"] else "no"


def mine(c, same=True):
    rows = [dict(r) for r in c.execute(
        "SELECT * FROM listings WHERE mine=1 ORDER BY status, title")]
    srch = {s["id"]: s for s in searches(c)}
    for r in rows:
        s = srch.get(r["my_search_id"])
        if s:
            s2 = {**s, "shipping": compare_mode(r, same)}
            act = [l["price"] for l in active_listings(c, s2)
                   if not l["hidden"] and not l["mine"] and l["price"] is not None]
            r["market"] = search_stats(c, s2)
            r["percentile"] = percentile_in(r["price"], act)
            r["cheaper"] = sum(1 for p in act if r["price"] is not None and p < r["price"])
            r["compared"] = len(act)
            r["compare"] = s2["shipping"]
            r["search_name"] = s["name"]
    return rows


def watched(c):
    return [dict(r) for r in c.execute(
        "SELECT * FROM listings WHERE watched=1 ORDER BY "
        "CASE status WHEN 'active' THEN 0 WHEN 'reserved' THEN 1 ELSE 2 END, status_changed_at DESC")]


def events(c, limit=100, only_flagged=False):
    q = ("SELECT e.*, l.title, l.url, l.image, l.watched, l.mine FROM events e "
         "LEFT JOIN listings l ON l.id=e.listing_id ")
    if only_flagged:
        q += "WHERE (l.watched=1 OR l.mine=1) "
    else:
        q += "WHERE e.type!='new' "
    q += "ORDER BY e.ts DESC LIMIT ?"
    return [dict(r) for r in c.execute(q, (limit,))]


def auto_assign(c):
    """Asigna mis anuncios a la primera búsqueda cuyos filtros pasen el título."""
    ss = searches(c)
    for r in c.execute("SELECT id, title FROM listings WHERE mine=1 AND my_search_id IS NULL").fetchall():
        t = norm(r["title"])
        for s in ss:
            kws = [w for w in norm(s["keywords"]).split() if len(w) > 2]
            if passes_filters({"title": r["title"]}, s) and kws and all(w in t for w in kws):
                c.execute("UPDATE listings SET my_search_id=? WHERE id=?", (s["id"], r["id"]))
                break
    c.commit()


# ---------- búsquedas sugeridas y precio objetivo ----------
import re as _re

STOP = set("""vendo venta vende se nuevo nueva nuevos nuevas como perfecto perfecta estado precinto
precintado precintada con sin de del la el los las y en para por a un una oferta urge envio
gratis impecable original libre caja completo completa usado usada muy buen bueno buena poco uso
mas color negro blanco ocasion regalo garantia factura""".split())


def suggest_keywords(title):
    toks = [t for t in _re.findall(r"[a-z0-9]+", norm(title)) if t not in STOP and len(t) > 1]
    model = next((t for t in toks if _re.search(r"[a-z]", t) and _re.search(r"\d", t)), "")
    return " ".join(toks[:4]), model


def suggestions(c):
    out, seen = [], set()
    for r in c.execute("SELECT * FROM listings WHERE mine=1 AND my_search_id IS NULL "
                       "AND status IN ('active','reserved') ORDER BY title").fetchall():
        kw, model = suggest_keywords(r["title"])
        if not kw or kw in seen:
            continue
        seen.add(kw)
        out.append({"listing_id": r["id"], "title": r["title"], "price": r["price"],
                    "image": r["image"], "keywords": kw, "include_words": model,
                    "shipping": "any" if r["shippable"] is None else ("yes" if r["shippable"] else "no")})
    return out


def target_price(c, l, s, days=30, same=True):
    """Precio recomendado para mi anuncio frente a anuncios comparables
    (misma búsqueda y, si same, mismo envío que el mío)."""
    ship = l.get("shippable") if same else None
    same = (lambda x: True) if ship is None else (lambda x: x["shippable"] is None or x["shippable"] == ship)
    act = [x for x in active_listings(c, {**s, "shipping": "any"})
           if not x["hidden"] and not x["mine"] and x["price"] is not None and same(x)]
    gone = [x for x in disappeared_listings(c, {**s, "shipping": "any"}, days)
            if not x["hidden"] and x["id"] != l["id"] and x["price"] is not None and same(x)]
    a, g = _summary([x["price"] for x in act]), _summary([x["price"] for x in gone])
    dom = [(x["status_changed_at"] - x["first_seen"]) / DAY for x in gone
           if x["first_seen"] and x["status_changed_at"]]
    if g["n"] >= 3:
        target, low, high = g["median"], g["p25"], g["p75"]
        fast = min(g["p25"], a["p25"]) if a["n"] >= 3 else g["p25"]
        basis = "gone"
    elif a["n"] >= 3:
        target, low, high, fast = a["p25"], a["p25"], a["median"], a["min"]
        basis = "active"
    elif a["n"] or g["n"]:
        vals = [x["price"] for x in act + gone]
        target = round(statistics.median(vals), 2)
        low, high, fast = min(vals), max(vals), min(vals)
        basis = "few"
    else:
        return {"basis": "none", "active": a, "gone": g, "shippable": ship,
                "compare": "any" if ship is None else ("yes" if ship else "no")}
    res = {"target": round(target), "low": low, "high": high, "fast": round(fast),
           "basis": basis, "active": a, "gone": g, "shippable": ship,
           "compare": "any" if ship is None else ("yes" if ship else "no"),
           "days_on_market": round(statistics.median(dom), 1) if dom else None,
           "cheaper_active": sum(1 for x in act if l["price"] is not None and x["price"] < l["price"])}
    if l.get("price") is not None:
        res["diff"] = round(l["price"] - res["target"], 2)
        res["diff_pct"] = round(100 * res["diff"] / res["target"]) if res["target"] else None
    return res


def targets(c, same=True):
    srch = {s["id"]: s for s in searches(c)}
    out = []
    for r in c.execute("SELECT * FROM listings WHERE mine=1 AND status IN ('active','reserved') "
                       "ORDER BY title").fetchall():
        r = dict(r)
        s = srch.get(r["my_search_id"])
        r["search_name"] = s["name"] if s else None
        r["target"] = target_price(c, r, s, same=same) if s else None
        out.append(r)
    return out


def save_similar(c, lid, ts, data):
    import json
    c.execute("INSERT INTO similar_cache VALUES(?,?,?) ON CONFLICT(listing_id) "
              "DO UPDATE SET ts=excluded.ts, data=excluded.data", (lid, ts, json.dumps(data)))
    c.commit()


def similar_cache(c):
    import json
    return {r["listing_id"]: {**json.loads(r["data"]), "ts": r["ts"]}
            for r in c.execute("SELECT * FROM similar_cache")}
