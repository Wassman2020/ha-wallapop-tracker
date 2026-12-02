"""Cliente mínimo para la API interna (no oficial) de Wallapop.

La API no está documentada y puede cambiar. Todo el parseo es tolerante:
si cambia la forma de la respuesta, el panel de Diagnóstico muestra la
respuesta cruda para poder ajustarlo.
"""
import asyncio
import json
import logging
import math
import random
import re
import time
from collections import deque
from urllib.parse import parse_qsl

import aiohttp

API = "https://api.wallapop.com/api/v3"
WEB = "https://es.wallapop.com"
log = logging.getLogger("wallapop")

HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "es-ES,es;q=0.9",
    "X-DeviceOS": "0",
    "Origin": WEB,
    "Referer": WEB + "/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
}


class NotFound(Exception):
    pass


class RateLimited(Exception):
    pass


class BadRequest(Exception):
    pass


DIAG = deque(maxlen=25)  # últimas peticiones, para el panel de diagnóstico


def _first(*vals):
    for v in vals:
        if v not in (None, "", [], {}):
            return v
    return None


def _text(v):
    if isinstance(v, dict):
        return _first(v.get("original"), v.get("translated"), v.get("text")) or ""
    return v or ""


def _price(it):
    p = it.get("price")
    if isinstance(p, dict):
        if p.get("amount") is not None:
            return float(p["amount"]), p.get("currency", "EUR")
        cash = p.get("cash")
        if isinstance(cash, dict) and cash.get("amount") is not None:
            return float(cash["amount"]), cash.get("currency", "EUR")
    if isinstance(p, (int, float)):
        return float(p), it.get("currency", "EUR")
    for k in ("sale_price", "salePrice"):
        if it.get(k) is not None:
            return float(it[k]), it.get("currency", "EUR")
    return None, "EUR"


def _image(it):
    imgs = it.get("images") or []
    if not imgs:
        return None
    img = imgs[0]
    if isinstance(img, str):
        return img
    urls = img.get("urls") or img
    return _first(urls.get("small"), urls.get("medium"), urls.get("big"),
                  urls.get("original"), img.get("small"), img.get("medium"))


STATUS_WORDS = {
    "sold": ("sold", "vendido", "vendida"),
    "reserved": ("reserved", "reservado", "reservada"),
}


def _flag(it, name):
    """Busca la marca en todas las formas que usa Wallapop: flags.sold,
    sold.flag, sold:true, is_sold, status/state:'SOLD'..."""
    v = it.get(name)
    if isinstance(v, dict):
        v = v.get("flag")
    flags = it.get("flags") or {}
    if v or flags.get(name) or it.get(f"is_{name}") or it.get(f"is{name.capitalize()}"):
        return True
    for k in ("status", "state", "item_status", "itemStatus", "sale_status"):
        st = it.get(k)
        if isinstance(st, dict):
            st = st.get("name") or st.get("value") or st.get("id")
        if isinstance(st, str) and st.lower() in STATUS_WORDS[name]:
            return True
    return False


def normalize(it):
    """Convierte un anuncio (de búsqueda, detalle o usuario) a un dict común."""
    if not isinstance(it, dict):
        return None
    if "content" in it and isinstance(it["content"], dict) and "id" not in it:
        it = it["content"]  # formato antiguo search_objects
    iid = it.get("id")
    if not iid:
        return None
    price, cur = _price(it)
    slug = _first(it.get("web_slug"), it.get("slug"), it.get("webSlug"))
    user = it.get("user") or {}
    flags = it.get("flags") or {}
    loc = it.get("location") or {}
    gone = bool(flags.get("expired") or flags.get("banned") or flags.get("onhold"))
    ship = it.get("shipping")
    if isinstance(ship, dict) and ship:
        shippable = ship.get("user_allows_shipping", ship.get("item_is_shippable"))
    else:
        shippable = _first(it.get("is_shippable"), it.get("shippable"),
                           it.get("supports_shipping"), flags.get("shippable"))
    return {
        "id": str(iid),
        "title": _text(it.get("title")).strip(),
        "description": _text(it.get("description"))[:500],
        "price": price,
        "currency": cur,
        "slug": slug,
        "url": f"{WEB}/item/{slug}" if slug else None,
        "image": _image(it),
        "city": _first(loc.get("city"), it.get("city")),
        "user_id": _first(it.get("user_id"), it.get("userId"), user.get("id")),
        "reserved": _flag(it, "reserved"),
        "sold": _flag(it, "sold"),
        "gone": gone,
        "shippable": None if shippable is None else bool(shippable),
        "lat": _first(loc.get("latitude"), loc.get("approximated_latitude")),
        "lon": _first(loc.get("longitude"), loc.get("approximated_longitude")),
        "distance_km": None,
    }


def haversine_km(lat1, lon1, lat2, lon2):
    r = math.radians
    a = (math.sin(r(lat2 - lat1) / 2) ** 2
         + math.cos(r(lat1)) * math.cos(r(lat2)) * math.sin(r(lon2 - lon1) / 2) ** 2)
    return round(6371 * 2 * math.asin(math.sqrt(a)), 1)


def _find_item_list(data):
    """Busca la lista de anuncios en una respuesta de búsqueda."""
    paths = [
        ("data", "section", "payload", "items"),
        ("data", "section", "items"),
        ("data", "items"),
        ("search_objects",),
        ("items",),
        ("data",),
    ]
    for path in paths:
        cur = data
        for k in path:
            cur = cur.get(k) if isinstance(cur, dict) else None
        if isinstance(cur, list):
            return cur
    # Último recurso: primera lista de dicts con id + precio
    stack = [data]
    while stack:
        cur = stack.pop()
        if isinstance(cur, list) and cur and isinstance(cur[0], dict) and "id" in cur[0] \
                and ("price" in cur[0] or "content" in cur[0]):
            return cur
        if isinstance(cur, dict):
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(x for x in cur if isinstance(x, (dict, list)))
    return []


def _next_page(data):
    meta = data.get("meta") if isinstance(data, dict) else None
    if isinstance(meta, dict):
        return _first(meta.get("next_page"), meta.get("next"))
    return None


class Client:
    def __init__(self, lat, lon, delay=(2.5, 5.0)):
        self.lat, self.lon = lat, lon
        self.delay = delay
        self.session = None
        self.requests = 0
        self.last_headers = {}

    async def __aenter__(self):
        self.session = aiohttp.ClientSession(headers=HEADERS,
                                             timeout=aiohttp.ClientTimeout(total=30))
        return self

    async def __aexit__(self, *exc):
        await self.session.close()

    def _dist(self, it):
        if it and it.get("lat") is not None and it.get("lon") is not None:
            try:
                it["distance_km"] = haversine_km(self.lat, self.lon, float(it["lat"]), float(it["lon"]))
            except (TypeError, ValueError):
                pass
        return it

    async def _get(self, url, params=None, as_json=True):
        if self.requests:
            await asyncio.sleep(random.uniform(*self.delay))
        self.requests += 1
        async with self.session.get(url, params=params) as r:
            text = await r.text()
            self.last_headers = r.headers
            DIAG.appendleft({"ts": time.time(), "url": str(r.url), "status": r.status,
                             "body": text[:3000]})
            if r.status in (404, 410):
                raise NotFound(url)
            if r.status in (403, 429):
                raise RateLimited(f"HTTP {r.status}")
            if r.status in (400, 422):
                raise BadRequest(f"HTTP {r.status}: {text[:200]}")
            if r.status >= 400:
                raise RuntimeError(f"HTTP {r.status}: {text[:200]}")
            return json.loads(text) if as_json else text

    async def search(self, s, max_pages=3):
        # Como la web en "Sin ubicación": toda España. Solo se manda la
        # ubicación si la búsqueda tiene distancia máxima.
        params = {"keywords": s["keywords"], "order_by": "most_relevance", "source": "search_box"}
        if s.get("distance_km"):
            params.update(latitude=self.lat, longitude=self.lon)
        if s.get("min_price") is not None:
            params["min_sale_price"] = s["min_price"]
        if s.get("max_price") is not None:
            params["max_sale_price"] = s["max_price"]
        if s.get("distance_km"):
            params["distance_in_km"] = s["distance_km"]
        if s.get("shipping") == "yes":
            params["is_shippable"] = "true"
        if s.get("extra_params"):
            params.update(parse_qsl(s["extra_params"].lstrip("?&")))
        out, seen, nxt = [], set(), None
        for _ in range(max_pages):
            p = dict(params)
            if nxt:
                p["next_page"] = nxt
            try:
                data = await self._get(f"{API}/search", p)
            except BadRequest:
                if "latitude" in p:
                    raise
                # la API exige ubicación: reintenta con el centro configurado
                params.update(latitude=self.lat, longitude=self.lon)
                p.update(latitude=self.lat, longitude=self.lon)
                data = await self._get(f"{API}/search", p)
            batch = [self._dist(normalize(x)) for x in _find_item_list(data)]
            batch = [b for b in batch if b and b["id"] not in seen]
            seen.update(b["id"] for b in batch)
            out += batch
            nxt = _next_page(data) or self.last_headers.get("X-NextPage")
            if not nxt or not batch:
                break
        return out

    async def item(self, item_id):
        data = await self._get(f"{API}/items/{item_id}")
        if isinstance(data, dict) and "id" not in data:
            data = _first(data.get("data"), data.get("item"), data.get("content")) or data
        it = self._dist(normalize(data))
        if not it:
            raise RuntimeError("Respuesta de anuncio sin id")
        return it

    async def user_items(self, user_id, max_pages=5):
        out, nxt = [], None
        for _ in range(max_pages):
            p = {"next_page": nxt} if nxt else None
            data = await self._get(f"{API}/users/{user_id}/items", p)
            batch = [self._dist(normalize(x)) for x in _find_item_list(data)]
            out += [b for b in batch if b]
            nxt = _next_page(data)
            if not nxt or not batch:
                break
        return out

    async def resolve_url(self, url):
        """De una URL de anuncio saca (item_id, user_id) leyendo la página web."""
        m = re.search(r"/item/([^/?#]+)", url)
        if not m:
            raise ValueError("No parece una URL de anuncio de Wallapop (/item/...)")
        slug = m.group(1)
        html = await self._get(f"{WEB}/item/{slug}", as_json=False)
        nd = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
        if nd:
            try:
                stack = [json.loads(nd.group(1))]
                while stack:
                    cur = stack.pop()
                    if isinstance(cur, dict):
                        if slug in (cur.get("slug"), cur.get("webSlug"), cur.get("web_slug")) \
                                and cur.get("id"):
                            user = cur.get("user") or {}
                            return str(cur["id"]), _first(cur.get("userId"), cur.get("user_id"),
                                                          user.get("id"))
                        stack.extend(cur.values())
                    elif isinstance(cur, list):
                        stack.extend(cur)
            except ValueError:
                pass
        iid = re.search(r'"itemId"\s*:\s*"([a-z0-9]+)"', html)
        uid = re.search(r'"userId"\s*:\s*"([a-z0-9]+)"', html)
        if iid:
            return iid.group(1), uid.group(1) if uid else None
        raise RuntimeError("No encontré el id del anuncio en la página")
