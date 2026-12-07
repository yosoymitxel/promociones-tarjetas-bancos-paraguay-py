"""Ubica en OpenStreetMap los comercios de promos.json y guarda locations.json.

Corre en CI antes de generar el sitio: el navegador ya no geocodifica, solo
lee coordenadas. Caché incremental: cada corrida busca a lo sumo MAX_NEW
nombres nuevos (Nominatim pide 1 req/s) y reintenta los vacíos cada 30 días.
"""
import json, re, sys, time, unicodedata
from pathlib import Path
import httpx

PATH = Path("locations.json")
MAX_NEW = int(sys.argv[1]) if len(sys.argv) > 1 else 400
RETRY_EMPTY = 30 * 86400
MAX_BRANCHES = 60  # tope por cadena: acota el JSON y los pines
GENERIC = {"hipermercado", "hipermercados", "supermercado", "supermercados", "farmacia", "farmacias",
           "restaurant", "restaurante", "cafe", "tienda", "shop", "sa", "srl", "py", "paraguay"}
SKIP_CLASS = {"highway", "boundary", "place", "railway", "waterway", "natural"}


def norm(text: str) -> str:
    text = unicodedata.normalize("NFD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def store_name(title: str) -> str:
    """'Hipermercado Luisito - Miércoles de Supermercados' -> 'Hipermercado Luisito'."""
    return re.split(r"\s+[-–—|:]\s+|\s*\(", str(title))[0].strip()


def store_key(title: str) -> str:
    return norm(store_name(title)).replace(" ", "")


def core(name: str) -> str:
    words = [w for w in norm(name).split() if w not in GENERIC]
    return " ".join(words) or norm(name)


def lookup(client: httpx.Client, name: str) -> list[dict]:
    r = client.get("https://nominatim.openstreetmap.org/search", params={
        "q": core(name), "format": "jsonv2", "countrycodes": "py", "limit": 40, "namedetails": 1})
    r.raise_for_status()
    want, out, seen = core(name), [], set()
    for x in r.json():
        if x.get("category") in SKIP_CLASS:
            continue
        got = core(x.get("name") or "")
        if not got or not (want in got or (len(got) >= 5 and got in want)):
            continue
        pt = (round(float(x["lat"]), 4), round(float(x["lon"]), 4))
        if pt in seen:
            continue
        seen.add(pt)
        out.append([pt[0], pt[1], x.get("name", ""), ", ".join(x.get("display_name", "").split(", ")[2:4])])
    return out[:MAX_BRANCHES]


def main() -> None:
    promos = json.loads(Path("promos.json").read_text(encoding="utf-8"))
    cache = json.loads(PATH.read_text(encoding="utf-8")) if PATH.exists() else {}
    names = {}
    for p in promos:
        k = store_key(p["title"])
        if len(k) >= 3:
            names.setdefault(k, store_name(p["title"]))
    now, done = time.time(), 0
    todo = [k for k in names if k not in cache or (not cache[k]["items"] and now - cache[k]["at"] > RETRY_EMPTY)]
    with httpx.Client(headers={"User-Agent": "promospy-map/1.0 (github.com/yosoymitxel)"}, timeout=20) as client:
        for k in todo[:MAX_NEW]:
            try:
                cache[k] = {"q": names[k], "at": int(now), "items": lookup(client, names[k])}
                done += 1
            except Exception as e:  # red o rate-limit: se sigue en la próxima corrida
                print("geocode:", names[k], e)
                break
            time.sleep(1.1)
    PATH.write_text(json.dumps(cache, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    # Lo que baja el navegador (solo al abrir el mapa): {clave: [nombre, [[lat,lon,nombre,zona],...]]}
    Path("locations.min.json").write_text(json.dumps(
        {k: [v["q"], v["items"]] for k, v in cache.items() if v["items"] and k in names},
        ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    hit = sum(1 for k in names if cache.get(k, {}).get("items"))
    print(f"[geocode] {done} nuevas · {hit}/{len(names)} comercios ubicados")


if __name__ == "__main__":
    main()
