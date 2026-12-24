#!/usr/bin/env python3
"""nuestra.py 1.0.1 — «Nuestra previsión» de calentamientoglobal.es, para la web (/el-tiempo/) y la app.

Mezcla lo que dicen AEMET, ECMWF, ICON, GFS y ARPEGE para cada municipio, después de quitarle a cada uno lo que
ha fallado en las últimas tres semanas, y pesa cada uno por su acierto.

  ENTRADAS
    docs/ayer/hist/<prov>.json   (de ayer.py, este mismo repo) la previsión de la víspera de cada modelo por municipio
                                 y lo medido por estación, día a día. De aquí salen el sesgo y el acierto.
    nuestra_tramos.json          municipio → [km a su estación, desnivel]. Fijo; sale del maestro del almacén.
    modelos/<prov>.json y prediccion/<prov>.json publicados por temperaturas-mar-espana (su docs/ es la raíz): lo previsto para hoy y los
                                 cuatro días siguientes.

  DOS TRAMOS (medido el 24-12-2026, prueba3_vecina.py: la corrección no se hereda de una estación vecina)
    tramo 1  estación a 5 km o menos y 150 m o menos de desnivel: sesgo y pesos PROPIOS del municipio frente a su
             estación; lleva marcador (cuánto fallamos nosotros y cuánto AEMET) y los últimos días comprobados.
    tramo 2  el resto: la mitad es AEMET y la otra mitad la mezcla de los cuatro modelos, todos con su sesgo GENERAL
             (el medio de los municipios del tramo 1). Medido con prueba4_mitad.py: 1,13 frente a 1,18 de AEMET en la
             máxima y 1,40 frente a 1,43 en la mínima, y nunca peor que AEMET aunque haya desnivel. Sin marcador.

  SALIDAS
    docs/nuestra/<prov>.json     por municipio: tramo, estación, cinco días (máxima, mínima, margen, AEMET) y, en el
                                 tramo 1, marcador de 30 días, últimos 7 días comprobados y el detalle de mañana.
    docs/nuestra/estado.json     recuentos y el marcador de España (para la página de método).

Todo en décimas de grado, enteros. Nunca inventa: con menos de dos fuentes para un día no hay cifra (null).
Entorno de pruebas: CG_LOCAL=<carpeta con modelos/ y prediccion/>, CG_AHORA=AAAA-MM-DDTHH:MM (UTC).
"""
import json
import math
import os
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

VERSION = "1.0.1"
WEB = "https://davidbebow.github.io/temperaturas-mar-espana/"
PROVINCIAS = ["%02d" % i for i in range(1, 53)]
MODELOS = ["aemet", "ecmwf", "icon", "gfs", "arpege"]
MADRID = ZoneInfo("Europe/Madrid")
HIST = "docs/ayer/hist"
TRAMOS = "nuestra_tramos.json"
SALIDA = "docs/nuestra"
VENTANA = 21            # días para el sesgo y los pesos
MIN_DIAS = 10           # días con dato para fiarse del sesgo propio
K = 5                   # encoge el sesgo propio hacia el general (pesa como K días)
DIAS_MARCADOR = 30
MIN_MARCADOR = 15       # días comprobados para enseñar marcador
T1_KM, T1_DESNIVEL = 5.0, 150
DIAS_PREV = 5           # hoy y cuatro más
MAX_PASADA_H, MAX_AEMET_H = 36, 30
MIN_FUENTES = 2
MIN_MUNICIPIOS = 500
Z80 = 1.2816            # el 80 % central de una normal
# cuánto se ensancha el margen con los días (prueba2.py: ancho del margen a 1…5 días frente a 1 día)
ANCHO_DIA = {0: [1.0, 1.04, 1.09, 1.23, 1.36], 1: [1.0, 1.05, 1.11, 1.25, 1.39]}
# en el tramo 2 el fallo es mayor (1,13 frente a 0,95 en la máxima; 1,40 frente a 1,12 en la mínima)
ANCHO_T2 = {0: 1.20, 1: 1.25}
PESO_AEMET_T2 = 0.5
UA = {"User-Agent": "calentamientoglobal.es nuestra/" + VERSION}


def log(*a):
    print(*a, flush=True)


def leer(ruta):
    try:
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def escribir(ruta, obj):
    os.makedirs(os.path.dirname(ruta) or ".", exist_ok=True)
    with open(ruta + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(ruta + ".tmp", ruta)


def web(ruta):
    local = os.environ.get("CG_LOCAL")
    if local:
        return leer(os.path.join(local, ruta))
    for intento in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(WEB + ruta + "?t=%d" % time.time(), headers=UA), timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:                           # noqa: BLE001 — se reintenta y, si no, se queda sin ese fichero
            log("  no llega", ruta, type(e).__name__)
    return None


def ahora_utc():
    s = os.environ.get("CG_AHORA")
    if s:
        return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def momento(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def d10(v):
    return int(math.floor(v * 10 + 0.5)) if isinstance(v, (int, float)) and -60 < v < 60 else None


def red(v):
    return None if v is None else int(math.floor(v + 0.5))


# ───────────────────────── sumas acumuladas: estadística de una ventana en un paso ─────────────────────────
class Acum:
    """Sumas acumuladas de una serie de fallos (con huecos): n, suma y suma de cuadrados de cualquier tramo."""

    def __init__(self, fallos):
        n = s1 = s2 = 0
        self.n, self.s1, self.s2 = [0], [0.0], [0.0]
        for e in fallos:
            if e is not None:
                n += 1
                s1 += e
                s2 += e * e
            self.n.append(n)
            self.s1.append(s1)
            self.s2.append(s2)

    def tramo(self, a, b):                               # días [a, b)
        a = max(0, a)
        return self.n[b] - self.n[a], self.s1[b] - self.s1[a], self.s2[b] - self.s2[a]


class Suma:
    """Lo mismo, sumando muchas series: el fallo general de un modelo."""

    def __init__(self, dias):
        self.n, self.s1, self.s2 = [0] * dias, [0.0] * dias, [0.0] * dias

    def poner(self, fallos):
        for i, e in enumerate(fallos):
            if e is not None:
                self.n[i] += 1
                self.s1[i] += e
                self.s2[i] += e * e

    def cerrar(self):
        for nom in ("n", "s1", "s2"):
            v, ac, tot = getattr(self, nom), [0], 0
            for x in v:
                tot += x
                ac.append(tot)
            setattr(self, nom, ac)

    def tramo(self, a, b):
        a = max(0, a)
        return self.n[b] - self.n[a], self.s1[b] - self.s1[a], self.s2[b] - self.s2[a]


def sesgo_general(g, a, b):
    """(sesgo, error cuadrático en torno a él) del modelo en general, en los días [a, b)."""
    n, s1, s2 = g.tramo(a, b)
    if n < 50:
        return None
    s = s1 / n
    return s, max(s2 / n - s * s, 25.0)                  # suelo de 0,5° de dispersión


def sesgo_propio(ac, gen, a, b):
    """(sesgo, error cuadrático) del municipio, encogido hacia el general. None si no hay días bastantes."""
    n, s1, s2 = ac.tramo(a, b)
    if gen is None or n < MIN_DIAS:
        return None
    sg, vg = gen
    s = (s1 + K * sg) / (n + K)
    v = (s2 - 2 * s * s1 + n * s * s + K * vg) / (n + K)
    return s, max(v, 25.0)


def mezclar(valores, correc):
    """valores {modelo: décimas}, correc {modelo: (sesgo, ecm)} → (mezcla, nº de fuentes) o (None, n)."""
    num = den = 0.0
    n = 0
    for mo, v in valores.items():
        c = correc.get(mo)
        if v is None or c is None:
            continue
        w = 1.0 / c[1]
        num += w * (v - c[0])
        den += w
        n += 1
    if n < MIN_FUENTES:
        return None, n
    return num / den, n


def mezclar_t2(valores, correc):
    """Tramo 2: mitad AEMET (sin su sesgo general), mitad la mezcla de los modelos. Con una sola de las dos partes, esa."""
    a, c = valores.get("aemet"), correc.get("aemet")
    resto, n = mezclar({mo: v for mo, v in valores.items() if mo != "aemet"}, correc)
    if resto is None:                                    # menos de dos modelos: lo que haya, con AEMET
        return mezclar(valores, correc)
    if a is None or c is None:
        return resto, n
    return PESO_AEMET_T2 * (a - c[0]) + (1 - PESO_AEMET_T2) * resto, n + 1


# ───────────────────────── lo previsto para los próximos días ─────────────────────────
def previsto(modelos_j, pred_j, hoy, ahora):
    """{ine: [ {modelo: [tx, tn]} por día ]} para hoy y los DIAS_PREV-1 días siguientes."""
    out = {}
    if modelos_j:
        info = modelos_j.get("modelos") or {}
        for mo in ("ecmwf", "icon", "gfs", "arpege"):
            r = momento((info.get(mo) or {}).get("run"))
            if r is None or not timedelta(0) <= ahora - r <= timedelta(hours=MAX_PASADA_H):
                continue
            for ine, x in (modelos_j.get("municipios") or {}).items():
                s = (x or {}).get(mo)
                if not s or not s.get("f"):
                    continue
                try:
                    f0 = date.fromisoformat(s["f"])
                except ValueError:
                    continue
                tx, tn = s.get("tx") or [], s.get("tn") or []
                for k in range(DIAS_PREV):
                    i = (hoy + timedelta(days=k) - f0).days
                    a = d10(tx[i]) if 0 <= i < len(tx) else None
                    b = d10(tn[i]) if 0 <= i < len(tn) else None
                    if a is not None and b is not None and b > a:
                        a = b = None
                    if a is not None or b is not None:
                        out.setdefault(ine, [{} for _ in range(DIAS_PREV)])[k][mo] = [a, b]
    if pred_j:
        for ine, x in (pred_j.get("municipios") or {}).items():
            d = (x or {}).get("d") or {}
            e = momento(d.get("elab"))
            if e is None or not timedelta(0) <= ahora - e <= timedelta(hours=MAX_AEMET_H):
                continue
            for dd in d.get("dias") or []:
                try:
                    k = (date.fromisoformat(dd.get("f")) - hoy).days
                except (ValueError, TypeError):
                    continue
                if not 0 <= k < DIAS_PREV:
                    continue
                a, b = d10(dd.get("tx")), d10(dd.get("tn"))
                if a is not None and b is not None and b > a:
                    a = b = None
                if a is not None or b is not None:
                    out.setdefault(ine, [{} for _ in range(DIAS_PREV)])[k]["aemet"] = [a, b]
    return out


# ───────────────────────── principal ─────────────────────────
def main():
    ahora = ahora_utc()
    hoy = ahora.astimezone(MADRID).date()
    ref = leer(TRAMOS) or {}
    tramos, nombres = ref.get("m") or {}, ref.get("e") or {}
    hists = {p: leer(os.path.join(HIST, p + ".json")) for p in PROVINCIAS}
    hists = {p: h for p, h in hists.items() if h and h.get("m")}
    if not hists:
        log("Sin históricos: no se escribe nada.")
        return 1
    d0 = min(date.fromisoformat(h["d0"]) for h in hists.values())
    dias = max((date.fromisoformat(h["d0"]) - d0).days + h["dias"] for h in hists.values())

    # 1. fallos de cada municipio y modelo, alineados a d0, y tramo de cada municipio
    mun = {}                                             # ine → {prov, e, t, f: {mo: [fallos tx, fallos tn]}, p: {...previsto}, o: [x, n]}
    for p, h in hists.items():
        des = (date.fromisoformat(h["d0"]) - d0).days
        for ine, m in h["m"].items():
            e = m.get("e")
            est = (h.get("est") or {}).get(e)
            if not est:
                continue
            o = [[None] * dias, [None] * dias]
            for j, cl in ((0, "x"), (1, "n")):
                for i, v in enumerate(est.get(cl) or []):
                    if i + des < dias:
                        o[j][i + des] = v
            f, pv = {}, {}
            for mo in MODELOS:
                if mo not in m:
                    continue
                f[mo], pv[mo] = [[None] * dias, [None] * dias], [[None] * dias, [None] * dias]
                for j in (0, 1):
                    for i, v in enumerate(m[mo][j]):
                        if i + des >= dias or v is None:
                            continue
                        pv[mo][j][i + des] = v
                        if o[j][i + des] is not None:
                            f[mo][j][i + des] = v - o[j][i + des]
            km, desn = (tramos.get(ine) or [None, None])[:2]
            t = 1 if km is not None and km <= T1_KM and desn <= T1_DESNIVEL else 2
            mun[ine] = {"prov": p, "e": e, "t": t, "f": f, "p": pv, "o": o}

    # 2. el fallo general de cada modelo (municipios del tramo 1), por ventana
    gen = {mo: [Suma(dias), Suma(dias)] for mo in MODELOS}
    for x in mun.values():
        if x["t"] == 1:
            for mo, ff in x["f"].items():
                gen[mo][0].poner(ff[0])
                gen[mo][1].poner(ff[1])
    for mo in MODELOS:
        gen[mo][0].cerrar()
        gen[mo][1].cerrar()

    def generales(i, j):                                 # corrección general para predecir el día i
        return {mo: sesgo_general(gen[mo][j], i - VENTANA, i) for mo in MODELOS}

    cache_gen = {}

    def gen_de(i, j):
        if (i, j) not in cache_gen:
            cache_gen[(i, j)] = generales(i, j)
        return cache_gen[(i, j)]

    # 3. por municipio: la mezcla de cada día pasado (solo con lo anterior a ese día) y la de los próximos
    ultimo_med = max((i for x in mun.values() for i in range(dias - 1, -1, -1) if x["o"][0][i] is not None), default=None)
    if ultimo_med is None:
        log("Sin nada medido: no se escribe nada.")
        return 1
    i_hoy = (hoy - d0).days
    esp = {"n": 0, "nos": [0.0, 0.0], "aemet": [0.0, 0.0], "na": [0, 0], "nn": [0, 0]}
    resid_t1 = [[], []]                                  # fallos de la mezcla en el tramo 1, últimos 30 días (para el margen general)
    por_mun = {}
    for ine, x in mun.items():
        ac = {mo: [Acum(ff[0]), Acum(ff[1])] for mo, ff in x["f"].items()}
        x["ac"] = ac
        pas = [[None] * dias, [None] * dias]             # nuestra mezcla para cada día pasado
        if x["t"] == 1:
            for i in range(MIN_DIAS, min(dias, ultimo_med + 1)):
                for j in (0, 1):
                    g = gen_de(i, j)
                    cor = {mo: sesgo_propio(ac[mo][j], g.get(mo), i - VENTANA, i) for mo in ac}
                    vals = {mo: x["p"][mo][j][i] for mo in ac}
                    v, _ = mezclar(vals, cor)
                    pas[j][i] = v
        x["pas"] = pas

    ini30 = max(0, ultimo_med - DIAS_MARCADOR + 1)
    for ine, x in mun.items():
        if x["t"] != 1:
            continue
        for j in (0, 1):
            for i in range(ini30, ultimo_med + 1):
                o, v = x["o"][j][i], x["pas"][j][i]
                if o is not None and v is not None:
                    resid_t1[j].append(v - o)
    sd_gen = []
    for j in (0, 1):
        r = resid_t1[j]
        sd_gen.append(math.sqrt(sum(e * e for e in r) / len(r)) if len(r) >= 200 else None)

    # 4. lo previsto para hoy y los días siguientes
    tot = {"municipios": 0, "tramo1": 0, "tramo2": 0, "con_marcador": 0, "sin_cifra_hoy": 0, "fuentes": {}}
    salidas = {}
    for p in PROVINCIAS:
        if p not in hists:
            continue
        prev = previsto(web("modelos/%s.json" % p), web("prediccion/%s.json" % p), hoy, ahora)
        sal = {}
        for ine, x in mun.items():
            if x["prov"] != p or ine not in prev:
                continue
            ac, t = x["ac"], x["t"]
            fila = {"t": t, "e": x["e"]}
            if x["e"] in nombres:
                fila["en"] = nombres[x["e"]]
            cor = [None, None]
            for j in (0, 1):
                g = gen_de(min(i_hoy, dias), j)
                if t == 1:
                    cor[j] = {mo: (sesgo_propio(ac[mo][j], g.get(mo), min(i_hoy, dias) - VENTANA, min(i_hoy, dias)) if mo in ac else None)
                              or g.get(mo) for mo in MODELOS}
                else:
                    cor[j] = g
            # desviación del fallo de nuestra mezcla aquí (tramo 1) o la general ensanchada (tramo 2)
            sd = [None, None]
            for j in (0, 1):
                if sd_gen[j] is None:
                    continue
                if t == 1:
                    r = [x["pas"][j][i] - x["o"][j][i] for i in range(ini30, ultimo_med + 1)
                         if x["pas"][j][i] is not None and x["o"][j][i] is not None]
                    s2 = (sum(e * e for e in r) + K * sd_gen[j] ** 2) / (len(r) + K)
                    sd[j] = math.sqrt(s2)
                else:
                    sd[j] = sd_gen[j] * ANCHO_T2[j]
            d = []
            for k in range(DIAS_PREV):
                dia = prev[ine][k]
                v, n = [None, None], [0, 0]
                for j in (0, 1):
                    v[j], n[j] = (mezclar if t == 1 else mezclar_t2)({mo: par[j] for mo, par in dia.items()}, cor[j])
                if v[0] is not None and v[1] is not None and v[1] > v[0]:
                    v = [None, None]
                mg = [red(Z80 * sd[j] * ANCHO_DIA[j][k]) if sd[j] is not None and v[j] is not None else None for j in (0, 1)]
                ae = dia.get("aemet") or [None, None]
                d.append([red(v[0]), red(v[1]), mg[0], mg[1], ae[0], ae[1], min(n)])
                if k == 0:
                    tot["fuentes"][str(min(n))] = tot["fuentes"].get(str(min(n)), 0) + 1
            if all(q[0] is None and q[1] is None for q in d):
                continue
            fila["d"] = d
            if d[0][0] is None:
                tot["sin_cifra_hoy"] += 1
            if t == 1:
                # marcador: días con lo medido, nuestra mezcla y AEMET a la vez (la misma muestra para todos)
                m = {}
                for j in (0, 1):
                    idx = [i for i in range(ini30, ultimo_med + 1)
                           if x["o"][j][i] is not None and x["pas"][j][i] is not None and "aemet" in x["p"] and x["p"]["aemet"][j][i] is not None]
                    if len(idx) < MIN_MARCADOR:
                        m = {}
                        break
                    m.setdefault("n", []).append(len(idx))
                    m.setdefault("nos", []).append(red(sum(abs(x["pas"][j][i] - x["o"][j][i]) for i in idx) / len(idx)))
                    for mo in MODELOS:
                        if mo in x["p"]:
                            q = [abs(x["p"][mo][j][i] - x["o"][j][i]) for i in idx if x["p"][mo][j][i] is not None]
                            m.setdefault(mo, []).append(red(sum(q) / len(q)) if len(q) >= MIN_MARCADOR else None)
                    esp["nos"][j] += sum(abs(x["pas"][j][i] - x["o"][j][i]) for i in idx)
                    esp["aemet"][j] += sum(abs(x["p"]["aemet"][j][i] - x["o"][j][i]) for i in idx)
                    esp["nn"][j] += len(idx)
                if m:
                    fila["s"] = m
                    tot["con_marcador"] += 1
                    u = []
                    for i in range(ultimo_med, max(-1, ultimo_med - 7), -1):
                        if x["o"][0][i] is None and x["o"][1][i] is None:
                            continue
                        a = x["p"].get("aemet") or [[None] * dias, [None] * dias]
                        u.append([(d0 + timedelta(days=i)).isoformat(), x["o"][0][i], red(x["pas"][0][i]), a[0][i],
                                  x["o"][1][i], red(x["pas"][1][i]), a[1][i]])
                    fila["u"] = u
                    # el detalle de mañana (o de hoy si no hay mañana): lo que dice cada uno y su sesgo
                    k = 1 if d[1][0] is not None else 0
                    det = {}
                    for mo, par in prev[ine][k].items():
                        c = [cor[0].get(mo), cor[1].get(mo)]
                        det[mo] = [par[0], red(c[0][0]) if c[0] else None, par[1], red(c[1][0]) if c[1] else None]
                    fila["det"] = {"k": k, "m": det}
            tot["municipios"] += 1
            tot["tramo%d" % t] += 1
            sal[ine] = fila
        salidas[p] = sal

    if tot["municipios"] < MIN_MUNICIPIOS:
        log("Solo %d municipios con cifra: no se escribe nada y queda lo anterior." % tot["municipios"])
        return 1
    gen_txt = ahora.strftime("%Y-%m-%dT%H:%M:%SZ")
    for p, sal in salidas.items():
        escribir(os.path.join(SALIDA, p + ".json"),
                 {"v": 1, "gen": gen_txt, "prov": p, "hoy": hoy.isoformat(), "medido_hasta": (d0 + timedelta(days=ultimo_med)).isoformat(), "m": sal})
    g_hoy = [gen_de(min(i_hoy, dias), j) for j in (0, 1)]
    estado = {"v": VERSION, "gen": gen_txt, "hoy": hoy.isoformat(), "medido_hasta": (d0 + timedelta(days=ultimo_med)).isoformat(),
              "recuento": tot,
              "espana_30d": {"pares": esp["nn"],
                             "nos": [red(esp["nos"][j] / esp["nn"][j]) if esp["nn"][j] else None for j in (0, 1)],
                             "aemet": [red(esp["aemet"][j] / esp["nn"][j]) if esp["nn"][j] else None for j in (0, 1)]},
              "sesgo_general": {mo: [red(g_hoy[j][mo][0]) if g_hoy[j].get(mo) else None for j in (0, 1)] for mo in MODELOS},
              "margen_general": [red(Z80 * s) if s else None for s in sd_gen]}
    escribir(os.path.join(SALIDA, "estado.json"), estado)
    log(json.dumps(estado, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
