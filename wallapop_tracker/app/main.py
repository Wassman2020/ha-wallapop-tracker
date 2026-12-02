import asyncio
import json
import logging
import os
import random
import time
from pathlib import Path

import aiohttp
from aiohttp import web

import db as D
import similar as SIM
from wallapop import DIAG, Client, NotFound, RateLimited

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("tracker")

DATA = Path(os.environ.get("DATA_DIR", "/data"))
STATIC = Path(__file__).parent / "static"
DEFAULTS = {
    "latitude": 40.4168, "longitude": -3.7038, "interval_minutes": 180,
    "max_pages": 5, "max_detail_checks": 60, "notify_service": "", "my_user_id": "",
}

SEED = [
    {"name": "ZTE G5B1 (Vodafone 5G)", "keywords": "zte g5b1", "include_words": "g5b1",
     "exclude_words": "funda, soporte, antena"},
    {"name": "ZTE G5B2", "keywords": "zte g5b2", "include_words": "g5b2",
     "exclude_words": "funda, soporte, antena"},
    {"name": "Scalextric Compact Top Cyclone", "keywords": "scalextric compact top cyclone",
     "include_words": "cyclone", "exclude_words": ""},
]


def load_options():
    opts = dict(DEFAULTS)
    f = DATA / "options.json"
    if f.exists():
        try:
            opts.update({k: v for k, v in json.loads(f.read_text()).items() if v is not None})
        except ValueError:
            log.warning("options.json inválido, uso valores por defecto")
    return opts


OPT = load_options()
DATA.mkdir(parents=True, exist_ok=True)
CONN = D.connect(str(DATA / "wallapop.db"))
LOCK = asyncio.Lock()
RUN_NOW = asyncio.Event()
DISCARDED = {}  # search_id -> [(item, motivo)] del último ciclo
STATE = {"running": False, "last_run": None, "last_message": None, "next_run": None,
         "progress": None}

if not D.searches(CONN) and not D.get_setting(CONN, "seeded"):
    for s in SEED:
        D.create_search(CONN, s)
    D.set_setting(CONN, "seeded", "1")


# ---------------- notificaciones ----------------
def supervisor_token():
    """El token puede no llegar como variable de entorno (s6 la limpia);
    en ese caso está en el entorno del contenedor que guarda s6."""
    tok = os.environ.get("SUPERVISOR_TOKEN") or os.environ.get("HASSIO_TOKEN")
    if tok:
        return tok
    for p in ("/run/s6/container_environment/SUPERVISOR_TOKEN",
              "/var/run/s6/container_environment/SUPERVISOR_TOKEN"):
        try:
            return Path(p).read_text().strip()
        except OSError:
            pass
    return None


async def notify(title, message, url=None):
    token = supervisor_token()
    if not token:
        log.info("NOTIFY %s: %s", title, message)
        return
    svc = (OPT.get("notify_service") or "").strip()
    if svc.startswith("notify."):
        svc = svc[7:]
    if svc:
        path, payload = f"notify/{svc}", {"title": title, "message": message}
        if url:
            payload["data"] = {"url": url, "clickAction": url}
    else:
        path, payload = "persistent_notification/create", {
            "title": title, "message": message + (f"\n\n[Ver anuncio]({url})" if url else "")}
    try:
        async with aiohttp.ClientSession() as s:
            async with s.post(f"http://supervisor/core/api/services/{path}", json=payload,
                              headers={"Authorization": f"Bearer {token}"}) as r:
                if r.status >= 400:
                    log.warning("Notificación falló: %s %s", r.status, await r.text())
    except Exception as e:  # noqa: BLE001
        log.warning("Notificación falló: %s", e)


LABEL = {"sold": "vendido", "gone": "ha desaparecido", "reserved": "reservado",
         "active": "vuelve a estar disponible", "reappeared": "ha vuelto a aparecer"}


def describe(ev, info):
    t = info["title"] or ev["listing_id"]
    if ev["type"] == "price":
        old, new = float(ev["old"]), float(ev["new"])
        arrow = "baja" if new < old else "sube"
        return f"{t}: {arrow} de {old:g} € a {new:g} €"
    return f"{t}: {LABEL.get(ev['type'], ev['type'])}"


async def flush_notifications(evs):
    for ev in evs:
        if ev["type"] == "new":
            continue
        info = D.is_flagged(CONN, ev["listing_id"])
        if not info or not (info["watched"] or info["mine"]):
            continue
        prefix = "Tu anuncio" if info["mine"] else "Seguido"
        await notify(f"Wallapop · {prefix}", describe(ev, info), info["url"])


# ---------------- ciclo de comprobación ----------------
async def run_cycle():
    if LOCK.locked():
        return
    async with LOCK:
        STATE["running"] = True
        start = time.time()
        msgs, evs, updated = [], [], set()
        to_check = []
        reqs = 0
        try:
            async with Client(OPT["latitude"], OPT["longitude"]) as c:
                # 1) Búsquedas
                for s in D.searches(CONN, only_active=True):
                    STATE["progress"] = f"Buscando: {s['name']}"
                    try:
                        items = await c.search(s, OPT["max_pages"])
                    except RateLimited as e:
                        msgs.append(f"Wallapop limitó las peticiones ({e}); paro este ciclo")
                        D.search_error(CONN, s["id"], str(e))
                        break
                    except Exception as e:  # noqa: BLE001
                        log.exception("Búsqueda %s", s["name"])
                        D.search_error(CONN, s["id"], str(e)[:300])
                        msgs.append(f"{s['name']}: error {e}")
                        continue
                    ts = time.time()
                    kept, dropped = [], []
                    for i in items:
                        why = D.filter_reason(i, s)
                        (dropped.append({**i, "reason": why}) if why else kept.append(i))
                    DISCARDED[s["id"]] = dropped
                    for it in kept:
                        e, is_new = D.upsert_listing(CONN, it, ts)
                        evs += e
                        updated.add(it["id"])
                        D.link(CONN, it["id"], s["id"], ts)
                        if is_new and s.get("alert_below") and it["price"] is not None \
                                and it["price"] <= s["alert_below"] and s.get("last_run_at"):
                            await notify(f"Wallapop · {s['name']}",
                                         f"Nuevo: {it['title']} a {it['price']:g} €", it["url"])
                    D.mark_search_run(CONN, s["id"], ts, len(kept))
                    CONN.commit()
                    to_check += D.missing_for_search(CONN, s["id"], start)
                    msgs.append(f"{s['name']}: {len(kept)} de {len(items)} resultados")

                # 2) Mis anuncios
                mine_check = []
                uid = (OPT.get("my_user_id") or D.get_setting(CONN, "my_user_id") or "").strip()
                if uid:
                    STATE["progress"] = "Revisando mis anuncios"
                    try:
                        mine = await c.user_items(uid)
                        ts = time.time()
                        for it in mine:
                            e, _ = D.upsert_listing(CONN, it, ts, mine=True)
                            evs += e
                            updated.add(it["id"])
                        CONN.commit()
                        D.auto_assign(CONN)
                        msgs.append(f"Mis anuncios: {len(mine)}")
                    except Exception as e:  # noqa: BLE001
                        msgs.append(f"Mis anuncios: error {e}")
                    to_check += D.missing_mine(CONN, start)
                    # Tus anuncios se comprueban uno a uno en cada ciclo: la lista del
                    # perfil puede seguir mostrando como activo algo ya vendido.
                    mine_check = D.mine_active(CONN)[:40]

                # 3) Comprobar uno a uno los que faltan + seguidos
                priority = D.watched_to_check(CONN, start)
                queue, seen = [], set()
                for lid in mine_check:
                    if lid not in seen:
                        seen.add(lid)
                        queue.append(lid)
                for lid in priority + to_check:
                    if lid not in seen and lid not in updated:
                        seen.add(lid)
                        queue.append(lid)
                budget = OPT["max_detail_checks"] + len(mine_check)
                checked = 0
                for lid in queue[:budget]:
                    STATE["progress"] = f"Comprobando anuncios ({checked + 1}/{min(len(queue), budget)})"
                    ts = time.time()
                    try:
                        it = await c.item(lid)
                        e, _ = D.upsert_listing(CONN, it, ts)
                        evs += e
                        D.checked(CONN, lid, ts)
                    except NotFound:
                        # Si tu perfil lo acaba de listar, no lo damos por desaparecido
                        if lid not in updated:
                            evs += D.set_gone(CONN, lid, ts)
                        D.checked(CONN, lid, ts)
                    except RateLimited as e:
                        msgs.append(f"Limitado al comprobar anuncios ({e})")
                        break
                    except Exception as e:  # noqa: BLE001
                        log.warning("Detalle %s: %s", lid, e)
                    checked += 1
                    CONN.commit()
                if len(queue) > budget:
                    msgs.append(f"{len(queue) - budget} anuncios pendientes de comprobar (siguiente ciclo)")
                msgs.append(f"Comprobados uno a uno: {checked}")
                reqs = c.requests
        finally:
            CONN.commit()
            STATE.update(running=False, progress=None, last_run=time.time(),
                         last_message=" · ".join(msgs))
            CONN.execute("INSERT INTO runs(started,finished,requests,message) VALUES(?,?,?,?)",
                         (start, time.time(), reqs, STATE["last_message"]))
            CONN.commit()
        await flush_notifications(evs)
        log.info("Ciclo terminado: %s", STATE["last_message"])


async def scheduler(app):
    await asyncio.sleep(15)
    while True:
        try:
            await run_cycle()
        except Exception:  # noqa: BLE001
            log.exception("Error en el ciclo")
        wait = OPT["interval_minutes"] * 60 * random.uniform(0.9, 1.1)
        STATE["next_run"] = time.time() + wait
        try:
            await asyncio.wait_for(RUN_NOW.wait(), timeout=wait)
        except asyncio.TimeoutError:
            pass
        RUN_NOW.clear()


# ---------------- API web ----------------
routes = web.RouteTableDef()


def J(data, status=200):
    return web.json_response(data, status=status)


NOCACHE = {"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"}
def _version():
    try:
        return (Path(__file__).parent / "VERSION").read_text().strip() or "dev"
    except OSError:
        return "dev"


VERSION = _version()


@routes.get("/")
async def index(_):
    html = (STATIC / "index.html").read_text(encoding="utf-8").replace("__VERSION__", VERSION)
    return web.Response(text=html, content_type="text/html", headers=NOCACHE)


@web.middleware
async def no_cache_api(request, handler):
    resp = await handler(request)
    if request.path.startswith("/api/"):
        resp.headers.update(NOCACHE)
    return resp


@routes.get("/api/state")
async def state(_):
    return J({**STATE, "version": VERSION, "ha_api": bool(supervisor_token()), "interval_minutes": OPT["interval_minutes"],
              "my_user_id": OPT.get("my_user_id") or D.get_setting(CONN, "my_user_id"),
              "notify_service": OPT.get("notify_service")})


@routes.get("/api/searches")
async def list_searches(_):
    out = []
    for s in D.searches(CONN):
        s["stats"] = D.search_stats(CONN, s)
        out.append(s)
    return J(out)


@routes.post("/api/searches")
async def new_search(req):
    body = await req.json()
    try:
        sid = D.create_search(CONN, body)
    except ValueError as e:
        return J({"error": str(e)}, 400)
    if body.get("listing_id"):
        D.assign_search(CONN, body["listing_id"], sid)
    D.auto_assign(CONN)
    RUN_NOW.set()
    return J({"id": sid})


@routes.get("/api/suggestions")
async def get_suggestions(_):
    return J(D.suggestions(CONN))


@routes.get("/api/targets")
async def get_targets(req):
    return J(D.targets(CONN, req.query.get("cmp", "same") != "all"))


@routes.put("/api/searches/{sid}")
async def edit_search(req):
    D.update_search(CONN, int(req.match_info["sid"]), await req.json())
    return J({"ok": True})


@routes.delete("/api/searches/{sid}")
async def del_search(req):
    D.delete_search(CONN, int(req.match_info["sid"]))
    return J({"ok": True})


@routes.get("/api/searches/{sid}")
async def search_detail(req):
    s = D.get_search(CONN, int(req.match_info["sid"]))
    if not s:
        return J({"error": "No existe"}, 404)
    days = int(req.query.get("days", 30))
    return J({"search": s, "stats": D.search_stats(CONN, s, days),
              "active": D.active_listings(CONN, s),
              "disappeared": D.disappeared_listings(CONN, s, days),
              "discarded": DISCARDED.get(s["id"], [])})


@routes.post("/api/listings/{lid}/{action}")
async def listing_action(req):
    lid, action = req.match_info["lid"], req.match_info["action"]
    body = await req.json() if req.can_read_body else {}
    if action in ("watched", "hidden"):
        D.set_flag(CONN, lid, action, body.get("value", True))
    elif action == "sold":
        D.mark_sold(CONN, lid, time.time(), body.get("value", True))
    elif action == "assign":
        D.assign_search(CONN, lid, body.get("search_id"))
    else:
        return J({"error": "Acción desconocida"}, 400)
    return J({"ok": True})


@routes.get("/api/listings/{lid}/history")
async def listing_history(req):
    lid = req.match_info["lid"]
    return J({"listing": D.get_listing(CONN, lid), "history": D.history(CONN, lid)})


@routes.get("/api/watched")
async def get_watched(_):
    return J(D.watched(CONN))


@routes.get("/api/mine")
async def get_mine(req):
    return J(D.mine(CONN, req.query.get("cmp", "same") != "all"))


@routes.get("/api/events")
async def get_events(req):
    return J(D.events(CONN, int(req.query.get("limit", 100)),
                      req.query.get("flagged") == "1"))


@routes.post("/api/run")
async def run_now(_):
    RUN_NOW.set()
    return J({"ok": True})


@routes.post("/api/watch_url")
async def watch_url(req):
    """Seguir un anuncio pegando su URL (o marcar 'es mío' para fijar mi usuario)."""
    body = await req.json()
    try:
        async with Client(OPT["latitude"], OPT["longitude"]) as c:
            iid, uid = await c.resolve_url(body.get("url", ""))
            it = await c.item(iid)
    except Exception as e:  # noqa: BLE001
        return J({"error": f"No pude leer el anuncio: {e}"}, 400)
    ts = time.time()
    mine = bool(body.get("mine"))
    D.upsert_listing(CONN, it, ts, mine=mine)
    if mine:
        uid = uid or it.get("user_id")
        if uid:
            D.set_setting(CONN, "my_user_id", uid)
        D.auto_assign(CONN)
    else:
        D.set_flag(CONN, it["id"], "watched", True)
    CONN.commit()
    if mine:
        RUN_NOW.set()
    return J({"ok": True, "item": it, "user_id": uid})


@routes.post("/api/settings")
async def settings(req):
    body = await req.json()
    if "my_user_id" in body:
        D.set_setting(CONN, "my_user_id", (body["my_user_id"] or "").strip())
    return J({"ok": True})


SIM_LOCK = asyncio.Lock()


@routes.post("/api/similar")
async def run_similar(req):
    """Busca similares a uno de mis anuncios (listing_id) o a un texto libre."""
    body = await req.json()
    lid, text = body.get("listing_id"), (body.get("text") or "").strip()
    shippable = None
    if lid:
        l = D.get_listing(CONN, lid)
        if not l:
            return J({"error": "Anuncio no encontrado"}, 404)
        text = l["title"]
        if body.get("same_shipping", True) and l["shippable"] is not None:
            shippable = bool(l["shippable"])
    elif body.get("shipping") in ("yes", "no"):
        shippable = body["shipping"] == "yes"
    if len(text) < 3:
        return J({"error": "Escribe algo más concreto"}, 400)
    if SIM_LOCK.locked():
        return J({"error": "Ya hay una búsqueda de similares en marcha"}, 409)
    async with SIM_LOCK:
        mine_ids = {r["id"] for r in CONN.execute("SELECT id FROM listings WHERE mine=1")}
        try:
            async with Client(OPT["latitude"], OPT["longitude"]) as c:
                res = await SIM.find_similar(c, text, exclude_ids=mine_ids, shippable=shippable)
        except Exception as e:  # noqa: BLE001
            return J({"error": f"Wallapop: {e}"}, 502)
    res["ts"] = time.time()
    if lid:
        D.save_similar(CONN, lid, res["ts"], res)
    return J(res)


SIM_ALL = {"running": False, "done": 0, "total": 0, "current": None, "error": None, "finished": None}


async def _similar_all(ids):
    SIM_ALL.update(running=True, done=0, total=len(ids), error=None, current=None)
    try:
        async with SIM_LOCK:
            mine_ids = {r["id"] for r in CONN.execute("SELECT id FROM listings WHERE mine=1")}
            async with Client(OPT["latitude"], OPT["longitude"]) as c:
                for lid in ids:
                    l = D.get_listing(CONN, lid)
                    if not l:
                        continue
                    SIM_ALL["current"] = l["title"]
                    ship = None if l["shippable"] is None else bool(l["shippable"])
                    try:
                        res = await SIM.find_similar(c, l["title"], exclude_ids=mine_ids,
                                                     shippable=ship)
                    except RateLimited as e:
                        SIM_ALL["error"] = f"Wallapop limitó las peticiones ({e}); reinténtalo más tarde"
                        break
                    except Exception as e:  # noqa: BLE001
                        log.warning("Similares %s: %s", lid, e)
                        SIM_ALL["done"] += 1
                        continue
                    res["ts"] = time.time()
                    D.save_similar(CONN, lid, res["ts"], res)
                    SIM_ALL["done"] += 1
    finally:
        SIM_ALL.update(running=False, current=None, finished=time.time())


@routes.post("/api/similar_all")
async def similar_all(req):
    body = await req.json() if req.can_read_body else {}
    if SIM_ALL["running"] or SIM_LOCK.locked():
        return J({"error": "Ya hay una búsqueda de similares en marcha"}, 409)
    q = "SELECT id FROM listings WHERE mine=1 AND status IN ('active','reserved')"
    if body.get("only_missing"):
        q += " AND id NOT IN (SELECT listing_id FROM similar_cache)"
    ids = [r["id"] for r in CONN.execute(q + " ORDER BY title")]
    if not ids:
        return J({"error": "No hay anuncios pendientes"}, 400)
    asyncio.create_task(_similar_all(ids))
    return J({"ok": True, "total": len(ids)})


@routes.get("/api/similar_all")
async def similar_all_state(_):
    return J(SIM_ALL)


@routes.get("/api/similar")
async def get_similar(_):
    return J(D.similar_cache(CONN))


@routes.get("/api/diag")
async def diag(_):
    runs = [dict(r) for r in CONN.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 15")]
    return J({"requests": list(DIAG), "runs": runs})


async def on_startup(app):
    app["sched"] = asyncio.create_task(scheduler(app))


def main():
    app = web.Application(middlewares=[no_cache_api])
    app.add_routes(routes)
    app.on_startup.append(on_startup)
    web.run_app(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8099)))


if __name__ == "__main__":
    main()
