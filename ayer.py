#!/usr/bin/env python3
"""ayer.py 1.1.1 — «Ayer, cerrado», la diana de los modelos y el marcador del año, para la app de calentamientoglobal.es.

Cada pasada hace lo que toque según la hora (todo es repetible: si una pasada se salta, la siguiente lo recoge):

  1. LO MEDIDO (todas las pasadas). Máxima y mínima de cada estación, del día de 0 a 24 h UTC (el día de las
     temperaturas diarias de AEMET), de docs/records/obs_dias.json de temperaturas-mar-espana, que ya acumula la
     observación horaria de AEMET. Solo entra un día con las 24 horas. Se marca provisional («p»).
  2. LO VALIDADO (una vez al día, desde las 03 UTC). Valores climatológicos diarios de AEMET (los validados) de los
     últimos 60 días, en trozos de 15 días: sustituyen a lo provisional («v»).
  3. LA PREVISIÓN PARA MAÑANA (de 19 a 22:59 UTC). De docs/modelos/<prov>.json (ECMWF, GFS, ICON, ARPEGE) y
     docs/prediccion/<prov>.json (AEMET) se guarda lo que dice cada uno para mañana. Un modelo con la pasada de más
     de 36 h (AEMET: elaborada hace más de 30 h) no entra. Se queda la última de la tarde.
  4. LAS SALIDAS (todas las pasadas):
       docs/ayer/<prov>.json       lo de ayer: medido, puesto para esa fecha, lo que dijo cada modelo, su fallo,
                                   el resumen de 30 días por modelo y el marcador de la temporada.
       docs/ayer/hist/<prov>.json  el histórico (hasta 365 días): previsión de cada modelo por municipio y lo medido
                                   por estación. Fallo = previsto − medido; lo calcula la app.
       docs/ayer/estado.json       recuentos de la pasada.

Nunca inventa: un dato que falta se queda vacío (null), un modelo que falta no se rellena, y si llegan muy pocas
estaciones o falta la clave, no se escribe nada y queda lo anterior.

Entorno: AEMET_API_KEY (solo para el paso 2), CG_LOCAL=<carpeta> para leer las entradas de disco (pruebas),
         CG_AHORA=AAAA-MM-DDTHH:MM (pruebas: reloj fijo).
"""
import gzip
import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

VERSION = "1.1.1"
WEB = "https://davidbebow.github.io/temperaturas-mar-espana/"
AEMET = "https://opendata.aemet.es/opendata/api"
PROVINCIAS = ["%02d" % i for i in range(1, 53)]
MODELOS = ["aemet", "ecmwf", "icon", "gfs", "arpege"]
MADRID = ZoneInfo("Europe/Madrid")
MAPA = "mapa.json"                                   # municipio → estación, el de ahora.py
SERIES = "ayer_ref/series_%d.txt.gz"                 # series diarias del almacén (fijas), en 3 trozos
SEMILLAS = ["ayer_ref/semilla_previsiones_almacen.json.gz", "ayer_ref/semilla_git.json.gz"]
MEDIDO = "estado/medido.json"
CONTROL = "estado/control.json"
SALIDA = "docs/ayer"
MEDIDO_DESDE = date(2026, 10, 16)                    # el día siguiente al último de las series del almacén
DIAS_HIST = 365
MAX_PASADA_H = 36
MAX_AEMET_H = 30
MIN_ESTACIONES = 300
MIN_MUNICIPIOS = 500
VENTANA_VALIDADO = 60
UA = {"User-Agent": "calentamientoglobal.es ayer/" + VERSION}
RANGO = {"tx": (-350, 500), "tn": (-400, 400)}       # décimas de grado: lo imposible se queda vacío


# ───────────────────────── utilidades ─────────────────────────
def log(*a):
    print(*a, flush=True)


def leer(ruta, gz=None):
    try:
        if gz or ruta.endswith(".gz"):
            with gzip.open(ruta, "rt", encoding="utf-8") as f:
                return json.load(f)
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def escribir(ruta, obj):
    os.makedirs(os.path.dirname(ruta) or ".", exist_ok=True)
    with open(ruta + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(ruta + ".tmp", ruta)


def traer(url, cab=None, timeout=60):
    pet = urllib.request.Request(url, headers=dict(UA, **(cab or {})))
    with urllib.request.urlopen(pet, timeout=timeout) as r:
        return r.read()


def texto(b):
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("latin-1")


def web(ruta):
    """Un fichero publicado en temperaturas-mar-espana (o en CG_LOCAL para las pruebas). None si falla."""
    local = os.environ.get("CG_LOCAL")
    if local:
        return leer(os.path.join(local, ruta))
    for intento in range(3):
        try:
            return json.loads(texto(traer(WEB + ruta + "?t=%d" % time.time(), timeout=60)))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
        except Exception:
            pass
        time.sleep(5 * (intento + 1))
    log("no se pudo leer", ruta)
    return None


def d10(v, var):
    """°C → décimas (int), con el filtro de rango. None si falta o es imposible."""
    try:
        x = float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return None
    if x != x:
        return None
    x = int(round(x * 10))
    lo, hi = RANGO[var]
    return x if lo <= x <= hi else None


def iso(s):
    if not s:
        return None
    s = str(s).strip().replace("Z", "+00:00")
    if len(s) == 16:
        s += ":00"
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(timezone.utc)


def run_de(s):
    """'2026-12-04T12:00Z' → datetime UTC."""
    return iso(str(s).replace("Z", "")) if s else None


# ───────────────────────── series de referencia ─────────────────────────
def indice_dia(f):
    """Posición del día en un año bisiesto (0..365): así el 29-2 tiene su sitio."""
    return (date(2000, f.month, f.day) - date(2000, 1, 1)).days


def cargar_series(ruta, estaciones):
    """{est: {anio: (tx[366], tn[366])}} en décimas, solo de las estaciones pedidas."""
    out = {}
    for i in range(1, 10):
        if os.path.exists(ruta % i):
            _leer_series(ruta % i, estaciones, out)
    return out


def _leer_series(ruta, estaciones, out):
    with gzip.open(ruta, "rt", encoding="utf-8") as f:
        for ln in f:
            if ln.startswith("#"):
                continue
            e, a, x, n = ln.rstrip("\n").split("|")
            if e not in estaciones:
                continue
            conv = lambda s: [int(v) if v else None for v in s.split(",")]
            out.setdefault(e, {})[int(a)] = (conv(x), conv(n))


def poner_en_series(series, medido):
    """Añade lo medido desde MEDIDO_DESDE (provisional o validado) a las series; lo medido manda."""
    d0 = date.fromisoformat(medido["d0"])
    for e, s in medido["e"].items():
        for i, (x, n) in enumerate(zip(s["x"], s["n"])):
            if x is None and n is None:
                continue
            f = d0 + timedelta(days=i)
            a = series.setdefault(e, {}).setdefault(f.year, ([None] * 366, [None] * 366))
            k = indice_dia(f)
            if x is not None:
                a[0][k] = x
            if n is not None:
                a[1][k] = n


# ───────────────────────── 1 y 2: lo medido ─────────────────────────
def medido_vacio():
    return {"d0": MEDIDO_DESDE.isoformat(), "e": {}}


def poner_medido(med, est, f, x, n, q):
    """Guarda un día de una estación. Lo validado no lo pisa lo provisional."""
    d0 = date.fromisoformat(med["d0"])
    i = (f - d0).days
    if i < 0:
        return False
    s = med["e"].setdefault(est, {"x": [], "n": [], "q": ""})
    while len(s["x"]) <= i:
        s["x"].append(None)
        s["n"].append(None)
        s["q"] += "-"
    if s["q"][i] == "v" and q == "p":
        return False
    if x is None and n is None:
        return False
    cambia = (s["x"][i], s["n"][i], s["q"][i]) != (x, n, q)
    s["x"][i], s["n"][i] = x, n
    s["q"] = s["q"][:i] + q + s["q"][i + 1:]
    return cambia


def provisional_de_records(med, obs_dias, estaciones):
    """De docs/records/obs_dias.json: días cerrados (anteriores al de hoy UTC) con las 24 horas."""
    hoy_utc = datetime.now(timezone.utc).date() if not os.environ.get("CG_AHORA") else ahora_utc().date()
    n = 0
    for fs, ests in ((obs_dias or {}).get("dias") or {}).items():
        try:
            f = date.fromisoformat(fs)
        except ValueError:
            continue
        if f >= hoy_utc:
            continue
        for est, o in ests.items():
            if est not in estaciones or not isinstance(o, dict):
                continue
            if bin(int(o.get("m") or 0)).count("1") < 24:
                continue
            x, nn = d10(o.get("tx"), "tx"), d10(o.get("tn"), "tn")
            if x is not None and nn is not None and nn > x:
                x = nn = None
            if poner_medido(med, est, f, x, nn, "p"):
                n += 1
    return n


def aemet_pide(ruta, clave):
    for intento in range(4):
        try:
            sobre = json.loads(texto(traer(AEMET + ruta, {"api_key": clave, "Accept": "application/json"})))
            est = sobre.get("estado")
            if est == 404:
                return []
            if est in (401, 403):
                log("AEMET: clave rechazada")
                return None
            if est == 200 and sobre.get("datos"):
                return json.loads(texto(traer(sobre["datos"], timeout=120)))
            log("AEMET: estado %s %s" % (est, sobre.get("descripcion")))
        except urllib.error.HTTPError as e:
            log("AEMET: HTTP %s" % e.code)
            if e.code in (401, 403):
                return None
        except Exception as e:
            log("AEMET: %s" % type(e).__name__)
        time.sleep(15 * (intento + 1))
    return None


def validados(med, clave, ayer, estaciones):
    """Valores climatológicos diarios (validados) de los últimos días, en trozos de 15."""
    ini = max(MEDIDO_DESDE, ayer - timedelta(days=VENTANA_VALIDADO - 1))
    n = trozos = 0
    while ini <= ayer:
        fin = min(ayer, ini + timedelta(days=14))
        filas = aemet_pide("/valores/climatologicos/diarios/datos/fechaini/%sT00:00:00UTC/fechafin/%sT23:59:59UTC/todasestaciones/"
                           % (ini.isoformat(), fin.isoformat()), clave)
        if filas is None:
            return None
        trozos += 1
        for r in filas:
            est = str(r.get("indicativo") or "").strip()
            if est not in estaciones:
                continue
            try:
                f = date.fromisoformat(str(r.get("fecha"))[:10])
            except ValueError:
                continue
            x, nn = d10(r.get("tmax"), "tx"), d10(r.get("tmin"), "tn")
            if x is not None and nn is not None and nn > x:
                x = nn = None
            if poner_medido(med, est, f, x, nn, "v"):
                n += 1
        ini = fin + timedelta(days=1)
        time.sleep(2)
    log("validados: %d trozos, %d días de estación nuevos o cambiados" % (trozos, n))
    return n


# ───────────────────────── 3: la previsión para mañana ─────────────────────────
def captura(modelos_j, pred_j, dia, momento):
    """{ine: {modelo: [tx, tn]}} y {ine: [nx, nn]} de lo publicado para `dia`, visto en `momento` (UTC)."""
    prev, norm = {}, {}
    if modelos_j:
        info = modelos_j.get("modelos") or {}
        vale = {}
        for mo in ("ecmwf", "icon", "gfs", "arpege"):
            r = run_de((info.get(mo) or {}).get("run"))
            vale[mo] = r is not None and timedelta(0) <= momento - r <= timedelta(hours=MAX_PASADA_H)
        for ine, x in (modelos_j.get("municipios") or {}).items():
            for mo in ("ecmwf", "icon", "gfs", "arpege"):
                s = (x or {}).get(mo)
                if not vale[mo] or not s or not s.get("f"):
                    continue
                k = (dia - date.fromisoformat(s["f"])).days
                tx = s.get("tx") or []
                tn = s.get("tn") or []
                a = d10(tx[k], "tx") if 0 <= k < len(tx) else None
                b = d10(tn[k], "tn") if 0 <= k < len(tn) else None
                if a is not None and b is not None and b > a:
                    a = b = None
                if a is not None or b is not None:
                    prev.setdefault(ine, {})[mo] = [a, b]
    if pred_j:
        for ine, x in (pred_j.get("municipios") or {}).items():
            d = (x or {}).get("d") or {}
            e = iso(d.get("elab"))
            for dd in d.get("dias") or []:
                if dd.get("f") != dia.isoformat():
                    continue
                if e is not None and timedelta(0) <= momento - e <= timedelta(hours=MAX_AEMET_H):
                    a, b = d10(dd.get("tx"), "tx"), d10(dd.get("tn"), "tn")
                    if a is not None and b is not None and b > a:
                        a = b = None
                    if a is not None or b is not None:
                        prev.setdefault(ine, {})["aemet"] = [a, b]
                nx = dd.get("nx", dd.get("cx"))
                nn = dd.get("nn", dd.get("cn"))
                if nx is not None or nn is not None:
                    norm[ine] = [d10(nx, "tx"), d10(nn, "tn")]
    return prev, norm


# ───────────────────────── histórico por provincia ─────────────────────────
def hist_vacio(prov, d0):
    return {"v": 1, "prov": prov, "d0": d0.isoformat(), "dias": 0, "m": {}, "est": {}}


def hist_poner(h, ine, est, dia, prev):
    d0 = date.fromisoformat(h["d0"])
    i = (dia - d0).days
    if i < 0:
        return
    if i >= h["dias"]:
        h["dias"] = i + 1
    m = h["m"].setdefault(ine, {"e": est})
    m["e"] = est
    for mo, (a, b) in prev.items():
        s = m.setdefault(mo, [[], []])
        for j, v in ((0, a), (1, b)):
            while len(s[j]) <= i:
                s[j].append(None)
            s[j][i] = v


def hist_recortar(h, ultimo):
    """Rellena con null hasta `ultimo`, deja como mucho DIAS_HIST días y copia lo medido de sus estaciones."""
    d0 = date.fromisoformat(h["d0"])
    n = (ultimo - d0).days + 1
    if n <= 0:
        return
    quitar = max(0, n - DIAS_HIST)
    for ine, m in h["m"].items():
        for mo in MODELOS:
            if mo in m:
                for j in (0, 1):
                    s = m[mo][j]
                    s.extend([None] * (n - len(s)))
                    m[mo][j] = s[quitar:n]
    h["d0"] = (d0 + timedelta(days=quitar)).isoformat()
    h["dias"] = n - quitar


def hist_medido(h, series):
    """Lo medido de cada estación del histórico, alineado con sus días (de las series: almacén + medido)."""
    d0 = date.fromisoformat(h["d0"])
    est = {}
    for ine, m in h["m"].items():
        e = m.get("e")
        if not e or e in est:
            continue
        x, n = [], []
        for i in range(h["dias"]):
            f = d0 + timedelta(days=i)
            a = (series.get(e) or {}).get(f.year)
            k = indice_dia(f)
            x.append(a[0][k] if a else None)
            n.append(a[1][k] if a else None)
        est[e] = {"x": x, "n": n}
    h["est"] = est


def calidad_medido(med, e, f):
    s = med["e"].get(e)
    if not s:
        return "a"                              # del almacén (serie diaria de AEMET)
    i = (f - date.fromisoformat(med["d0"])).days
    if i < 0:
        return "a"
    return s["q"][i] if i < len(s["q"]) else "-"


# ───────────────────────── puesto y marcador ─────────────────────────
def puesto(series_e, f, var):
    """[más alta, más baja, de cuántos años, desde, empates] de `var` en esta fecha. None con menos de 5 años antes."""
    j = 0 if var == "tx" else 1
    k = indice_dia(f)
    hoy = (series_e.get(f.year) or ([None] * 366, [None] * 366))[j][k]
    if hoy is None:
        return None
    vals = [(a, s[j][k]) for a, s in series_e.items() if a < f.year and s[j][k] is not None]
    if len(vals) < 5:
        return None
    v = [x for _, x in vals]
    return [1 + sum(1 for x in v if x > hoy), 1 + sum(1 for x in v if x < hoy), len(v) + 1,
            min(a for a, _ in vals), sum(1 for x in v if x == hoy)]


CONTADORES = {
    "helada": {"var": 1, "op": "le", "u": 0, "temp": "invierno"},
    "noche5": {"var": 1, "op": "lt", "u": 50, "temp": "invierno"},
    "calor35": {"var": 0, "op": "ge", "u": 350, "temp": "anio"},
    "calor30": {"var": 0, "op": "ge", "u": 300, "temp": "anio"},
    "calor25": {"var": 0, "op": "ge", "u": 250, "temp": "anio"},
}


def temporada_de(f, tipo):
    """(año con que se nombra, primer día) de la temporada de `f`."""
    if tipo == "invierno":
        a = f.year if f.month >= 7 else f.year - 1
        return a, date(a, 7, 1)
    return f.year, date(f.year, 1, 1)


def valor(series_e, f, j):
    a = series_e.get(f.year)
    return a[j][indice_dia(f)] if a else None


def cuenta(series_e, ini, fin, c):
    """(días que cumplen, días con dato, días del tramo) entre ini y fin, incluidos."""
    j, u, op = c["var"], c["u"], c["op"]
    si = con = tot = 0
    f = ini
    while f <= fin:
        tot += 1
        v = valor(series_e, f, j)
        if v is not None:
            con += 1
            if (op == "le" and v <= u) or (op == "lt" and v < u) or (op == "ge" and v >= u):
                si += 1
        f += timedelta(days=1)
    return si, con, tot


def tramo(a0, ini_actual, fin_actual):
    """El mismo tramo de temporada en otra temporada que empieza el año a0."""
    dias = (fin_actual - ini_actual).days
    ini = ini_actual.replace(year=a0)
    try:
        fin = ini + timedelta(days=dias)
    except OverflowError:
        return None, None
    return ini, fin


def marcador(series_e, ayer):
    """El contador de la temporada que toca, si vale para este sitio. None si no hay o no vale."""
    if not series_e:
        return None
    if ayer.month in (11, 12, 1, 2, 3, 4):
        candidatos = ["helada", "noche5"]
    else:
        candidatos = ["calor35", "calor30", "calor25"]
    for nombre in candidatos:
        c = CONTADORES[nombre]
        a_act, ini_act = temporada_de(ayer, c["temp"])
        # temporadas completas para la mediana (al menos el 90 % de los días con dato)
        totales = []
        anios = sorted({a for a in series_e} | {a - 1 for a in series_e})
        for a0 in anios:
            if a0 >= a_act:
                continue
            ini = date(a0, 7, 1) if c["temp"] == "invierno" else date(a0, 1, 1)
            fin = (date(a0 + 1, 6, 30) if c["temp"] == "invierno" else date(a0, 12, 31))
            si, con, tot = cuenta(series_e, ini, fin, c)
            if con >= 0.9 * tot:
                totales.append(si)
        if len(totales) < 5 or statistics.median(totales) < 3:
            continue
        # cada temporada, hasta la misma fecha
        calles = []
        for a0 in [x for x in anios if x < a_act] + [a_act]:
            ini, fin = tramo(a0, ini_act, ayer)
            if ini is None:
                continue
            si, con, tot = cuenta(series_e, ini, fin, c)
            if tot and con >= 0.9 * tot:
                calles.append([a0, si])
            elif a0 == a_act:
                calles = None
                break
        if not calles or calles[-1][0] != a_act or len(calles) < 6:
            return None
        hoy = calles[-1][1]
        antes = calles[:-1]
        vals = [v for _, v in antes]
        med_fecha = statistics.median(vals)
        # Aún no hay carrera (p. ej. heladas a primeros de noviembre): el bloque no sale
        if med_fecha < 1 and max(vals + [hoy]) < 3:
            return None
        mas = sum(1 for v in vals if v > hoy)
        igual = sum(1 for v in vals if v == hoy)
        rec = max(antes, key=lambda x: (x[1], x[0]))
        # calles a la vista: las 10 últimas temporadas y la actual; el récord, aunque sea más viejo
        vista = antes[-10:]
        if rec not in vista:
            vista = [rec] + vista
        return {"c": nombre, "u": c["u"] / 10, "temp": c["temp"], "hasta": ayer.isoformat(),
                "a": vista + [calles[-1]], "rec": rec, "de": len(calles), "desde": calles[0][0],
                "puesto": mas + 1, "empates": igual, "menos": sum(1 for v in vals if v < hoy) + 1,
                "med_fecha": med_fecha, "mediana": statistics.median(totales), "completas": len(totales)}
    return None


# ───────────────────────── resumen de aciertos ─────────────────────────
def resumen(h, ine, ultimo, dias):
    """{modelo: [días, distancia media, sesgo máx., sesgo mín.]} de los últimos `dias` días (décimas)."""
    m = h["m"].get(ine)
    if not m:
        return {}
    est = h["est"].get(m.get("e")) or {}
    d0 = date.fromisoformat(h["d0"])
    fin = (ultimo - d0).days
    ini = max(0, fin - dias + 1)
    out = {}
    for mo in MODELOS:
        if mo not in m:
            continue
        dist, bx, bn = [], [], []
        for i in range(ini, fin + 1):
            try:
                px, pn = m[mo][0][i], m[mo][1][i]
                ox, on = est["x"][i], est["n"][i]
            except (IndexError, KeyError):
                continue
            if None in (px, pn, ox, on):
                continue
            ex, en = px - ox, pn - on
            dist.append((ex * ex + en * en) ** 0.5)
            bx.append(ex)
            bn.append(en)
        if dist:
            r = lambda v: int(math.floor(v + 0.5))      # como Math.round de la app: mismas cifras en los dos sitios
            out[mo] = [len(dist), r(sum(dist) / len(dist)), r(sum(bx) / len(bx)), r(sum(bn) / len(bn))]
    return out


# ───────────────────────── reloj ─────────────────────────
def ahora_utc():
    s = os.environ.get("CG_AHORA")
    if s:
        return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


# ───────────────────────── semillas ─────────────────────────
def sembrar(hists, mapa, normales):
    """Previsiones guardadas antes de que existiera este proceso (almacén y historia de git)."""
    n = 0
    for ruta in SEMILLAS:
        s = leer(ruta)
        if not s:
            log("semilla ausente:", ruta)
            continue
        for fs, munis in sorted((s.get("f") or {}).items()):
            dia = date.fromisoformat(fs)
            for ine, prev in munis.items():
                est = mapa.get(ine)
                if not est:
                    continue
                h = hists.setdefault(ine[:2], hist_vacio(ine[:2], date(2026, 10, 3)))
                hist_poner(h, ine, est, dia, {mo: v for mo, v in prev.items() if mo in MODELOS})
                n += 1
        for fs, nv in (s.get("normales") or {}).items():
            normales[fs] = nv
    log("semilla: %d previsiones de municipio·día" % n)


# ───────────────────────── principal ─────────────────────────
def main():
    ahora = ahora_utc()
    local = ahora.astimezone(MADRID)
    hoy = local.date()
    ayer = hoy - timedelta(days=1)
    clave = os.environ.get("AEMET_API_KEY", "").strip()
    if not clave and not os.environ.get("CG_LOCAL"):
        log("Falta el secreto AEMET_API_KEY; no se escribe nada.")
        return 1
    mapa = (leer(MAPA) or {}).get("m") or {}
    if len(mapa) < 1500:
        log("El reparto municipio→estación tiene %d municipios; no se escribe nada." % len(mapa))
        return 1
    estaciones = set(mapa.values())
    control = leer(CONTROL) or {}
    med = leer(MEDIDO) or medido_vacio()

    # 1. lo medido provisional
    obs = web("records/obs_dias.json")
    n_prov = provisional_de_records(med, obs, estaciones) if obs else 0
    log("provisional: %d días de estación nuevos o cambiados" % n_prov)
    # Lo provisional sale de leer lo semillado (días del 18-10 en adelante, de la historia de git)
    for ruta in SEMILLAS:
        s = leer(ruta) if not control.get("semilla_medido") else None
        for est, dias in ((s or {}).get("medido") or {}).items():
            if est in estaciones:
                for fs, (x, n) in dias.items():
                    poner_medido(med, est, date.fromisoformat(fs), x, n, "p")
    control["semilla_medido"] = True

    # 2. lo validado, una vez al día
    if clave and ahora.hour >= 3 and control.get("validado_el") != ahora.date().isoformat():
        r = validados(med, clave, ayer, estaciones)
        if r is not None:
            control["validado_el"] = ahora.date().isoformat()

    # históricos
    hists = {}
    for p in PROVINCIAS:
        h = leer(os.path.join(SALIDA, "hist", p + ".json"))
        if h:
            hists[p] = h
    normales = control.get("normales") or {}
    if not hists:
        sembrar(hists, mapa, normales)

    # 3. la previsión para mañana, de 19 a 22:59 UTC
    capturados = 0
    if 19 <= ahora.hour <= 22:
        manana = hoy + timedelta(days=1)
        for p in PROVINCIAS:
            prev, norm = captura(web("modelos/%s.json" % p), web("prediccion/%s.json" % p), manana, ahora)
            h = hists.setdefault(p, hist_vacio(p, manana))
            for ine, pv in prev.items():
                if ine in mapa:
                    hist_poner(h, ine, mapa[ine], manana, pv)
                    capturados += 1
            normales.setdefault(manana.isoformat(), {}).update({k: v for k, v in norm.items() if k in mapa})
        log("previsión para %s: %d municipios" % (manana, capturados))
        control["capturado"] = {"dia": manana.isoformat(), "a": ahora.strftime("%Y-%m-%dT%H:%MZ"), "municipios": capturados}
    for k in sorted(normales)[:-4]:
        del normales[k]
    control["normales"] = normales

    # series (almacén + medido) y lluvia de ayer
    series = cargar_series(SERIES, estaciones)
    poner_en_series(series, med)

    con_ayer = [e for e in estaciones if (lambda a: a and a[0][indice_dia(ayer)] is not None and a[1][indice_dia(ayer)] is not None)((series.get(e) or {}).get(ayer.year))]
    log("estaciones con lo de ayer (%s): %d" % (ayer, len(con_ayer)))

    escribir(MEDIDO, med)
    if len(con_ayer) < MIN_ESTACIONES:
        escribir(CONTROL, control)
        log("Muy pocas estaciones con lo de ayer; las salidas no se tocan.")
        # el histórico sí se guarda, para no perder la previsión capturada
        for p, h in hists.items():
            hist_recortar(h, max(ayer, date.fromisoformat(h["d0"]) + timedelta(days=h["dias"] - 1)))
            hist_medido(h, series)
            escribir(os.path.join(SALIDA, "hist", p + ".json"), h)
        return 0

    # 4. salidas
    marc_cache = {}
    tot = {"municipios_cierre": 0, "municipios_diana": 0, "municipios_hist7": 0, "municipios_marcador": 0, "pesos": {}}
    for p in PROVINCIAS:
        h = hists.get(p)
        if h:
            ultimo = max(ayer, date.fromisoformat(h["d0"]) + timedelta(days=h["dias"] - 1))
            hist_recortar(h, ultimo)
            hist_medido(h, series)
            ruta = os.path.join(SALIDA, "hist", p + ".json")
            escribir(ruta, h)
            tot["pesos"]["hist/" + p] = os.path.getsize(ruta)
        lluvia = (web("lluvia_extra/%s.json" % p) or {}).get("municipios") or {}
        out = {"v": 1, "prov": p, "f": ayer.isoformat(), "gen": ahora.strftime("%Y-%m-%dT%H:%MZ"),
               "nota": "décimas de °C; día de 0 a 24 h UTC (temperatura) como los datos diarios de AEMET",
               "est": {}, "m": {}}
        for ine, e in sorted(mapa.items()):
            if ine[:2] != p:
                continue
            se = series.get(e) or {}
            a = se.get(ayer.year)
            k = indice_dia(ayer)
            tx, tn = (a[0][k], a[1][k]) if a else (None, None)
            if tx is None or tn is None:
                continue
            if e not in out["est"]:
                if e not in marc_cache:
                    marc_cache[e] = marcador(se, ayer)
                out["est"][e] = {"tx": tx, "tn": tn, "q": calidad_medido(med, e, ayer),
                                 "px": puesto(se, ayer, "tx"), "pn": puesto(se, ayer, "tn"),
                                 "marc": marc_cache[e]}
            fila = {"e": e}
            lx = lluvia.get(ine) or {}
            nest = (lx.get("est") or {}).get("n") or (lx.get("obs") or {}).get("n")
            if nest:
                fila["en"] = nest
            cal = lx.get("calendario") or {}
            try:
                i = (ayer - date.fromisoformat(cal["ini"])).days
                ll = cal["v"][i] if 0 <= i < len(cal["v"]) else None
            except (KeyError, ValueError, TypeError):
                ll = None
            if ll is not None:
                fila["ll"] = ll
                par = lx.get("parcial") or {}
                if par.get("fecha") == ayer.isoformat():
                    fila["llh"] = par.get("horas")
            nv = (normales.get(ayer.isoformat()) or {}).get(ine)
            if nv:
                fila["nor"] = nv
            if h and ine in h["m"]:
                d0 = date.fromisoformat(h["d0"])
                i = (ayer - d0).days
                pv = {}
                for mo in MODELOS:
                    s = h["m"][ine].get(mo)
                    if s and 0 <= i < len(s[0]) and (s[0][i] is not None or s[1][i] is not None):
                        pv[mo] = [s[0][i], s[1][i]]
                if pv:
                    fila["p"] = pv
                    tot["municipios_diana"] += 1
                r30 = resumen(h, ine, ayer, 30)
                if r30:
                    fila["r30"] = r30
                rt = resumen(h, ine, ayer, DIAS_HIST)
                if rt:
                    fila["nd"] = max(v[0] for v in rt.values())   # días del histórico (el modelo con más)
                    if fila["nd"] >= 7:
                        tot["municipios_hist7"] += 1
            out["m"][ine] = fila
            tot["municipios_cierre"] += 1
            if out["est"][e]["marc"]:
                tot["municipios_marcador"] += 1
        ruta = os.path.join(SALIDA, p + ".json")
        if out["m"]:
            escribir(ruta, out)
            tot["pesos"][p] = os.path.getsize(ruta)
    escribir(CONTROL, control)
    escribir(os.path.join(SALIDA, "estado.json"), dict(
        v=1, version=VERSION, gen=ahora.strftime("%Y-%m-%dT%H:%MZ"), ayer=ayer.isoformat(),
        estaciones_con_ayer=len(con_ayer), validado_el=control.get("validado_el"),
        capturado=control.get("capturado"), **tot))
    log("Hecho: %(municipios_cierre)d municipios con cierre, %(municipios_diana)d con diana, "
        "%(municipios_hist7)d con 7 días o más, %(municipios_marcador)d con marcador." % tot)
    return 0


if __name__ == "__main__":
    sys.exit(main())
