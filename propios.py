#!/usr/bin/env python3
"""propios.py 1.0.0 — los datos de los avisos propios de la app («Lo que no es normal»), para calentamientoglobal.es.

Cada tarde deja, por provincia, lo que hace falta para decidir los avisos de mañana. No decide quién recibe qué:
eso lo hace el plugin de WordPress cg-app-nativa-avisos (1.5.0 o posterior), que conoce los móviles, sus
preferencias, los topes y los avisos de AEMET.

  docs/propios/<prov>.json
    "f"   mañana (hora de Madrid o de Canarias): el día del que se avisa.
    "m"   por municipio con previsión de AEMET:
            tx, tn    máxima y mínima previstas para mañana (AEMET, °C)
            hx        máxima prevista para hoy (para «cambio de golpe»)
            fh        1 si hoy ya está fuera de lo normal (el aviso es solo para el primer día de cada episodio)
            llh       lluvia de hoy según los modelos (mediana; para no avisar dos veces del mismo episodio)
            nx, nn    normales de ese día (las de AEMET que trae la previsión; si faltan, las de la serie)
            ux, un    umbral de «fuera de lo normal»: el mayor de 6 °C y dos desviaciones típicas de esa fecha
            ll        lluvia de mañana según los modelos en el punto del municipio: [mediana, mínima, máxima,
                      cuántos modelos] en l/m², o null
            e         estación de la serie (la de «Ayer, cerrado»)
    "est" por estación:
            mn        mínima más baja de esta temporada (desde el 1 de julio) hasta ayer
            mx        máxima más alta de este año hasta ayer
            mxn       mínima más alta de este año hasta ayer
            ph        fecha habitual de la primera helada (mediana de las temporadas completas, «MM-DD»), o null
            nph       cuántas temporadas hay detrás de ph
  docs/propios/primeras/<prov>.json
    por estación, la primera helada de cada temporada: {"desde": año, "h": [días desde el 1 de julio | -1 si no
    heló | null si faltan datos]}. Para la ficha del aviso en la app.

Reglas probadas en claude/avisos-propios-fase1-prueba-2026-12-08.md (26 meses, 10 pueblos).
Nunca inventa: lo que falta se queda en null. Si llegan muy pocos municipios, no se escribe nada.

Entorno: CG_LOCAL=<carpeta> para leer las entradas de disco (pruebas), CG_AHORA=AAAA-MM-DDTHH:MM (reloj fijo).
"""
import json
import os
import statistics
import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import ayer as A

VERSION = "1.0.0"
SALIDA = "docs/propios"
PROVINCIAS = A.PROVINCIAS
MADRID = ZoneInfo("Europe/Madrid")
CANARIAS = ZoneInfo("Atlantic/Canary")
UMBRAL_MIN = 6.0          # °C
SIGMAS = 2.0
VENTANA = 7               # ± días para la normal y la desviación de la serie
MIN_ANIOS_SD = 8
MAX_RUN_H = 36
MIN_MUNICIPIOS = 500


def r1(x):
    return None if x is None else round(float(x), 1)


def tz_de(prov):
    return CANARIAS if prov in ("35", "38") else MADRID


def ventana(series_e, f, i, hasta_anio):
    """Valores (°C) de la variable i en ±VENTANA días de la fecha f, en los años anteriores a hasta_anio."""
    vals = []
    for a in series_e:
        if a >= hasta_anio:
            continue
        try:
            base = date(a, f.month, f.day)
        except ValueError:
            base = date(a, f.month, 28)
        for k in range(-VENTANA, VENTANA + 1):
            v = valor(series_e, base + timedelta(days=k), i)
            if v is not None:
                vals.append(v / 10)
    return vals


def normal_sd(series_e, f):
    """(nx, nn, sdx, sdn) de la serie, o Nones si hay menos de MIN_ANIOS_SD años."""
    out = []
    for i in (0, 1):
        v = ventana(series_e, f, i, f.year)
        anios = len({a for a in series_e if a < f.year})
        if anios < MIN_ANIOS_SD or len(v) < MIN_ANIOS_SD * 10:
            out.append((None, None))
        else:
            out.append((statistics.fmean(v), statistics.pstdev(v)))
    return out[0][0], out[1][0], out[0][1], out[1][1]


def valor(series_e, d, i):
    s = series_e.get(d.year)
    return None if not s else s[i][A.indice_dia(d)]


def estado_estacion(series_e, hoy):
    """Lo ya pasado esta temporada (hasta ayer) y la fecha habitual de la primera helada."""
    ayer = hoy - timedelta(days=1)
    ini_temp = date(hoy.year if hoy.month >= 7 else hoy.year - 1, 7, 1)
    mn = mx = mxn = None
    d = ini_temp
    while d <= ayer:
        n = valor(series_e, d, 1)
        if n is not None:
            mn = n if mn is None else min(mn, n)
        d += timedelta(days=1)
    d = date(hoy.year, 1, 1)
    while d <= ayer:
        x, n = valor(series_e, d, 0), valor(series_e, d, 1)
        if x is not None:
            mx = x if mx is None else max(mx, x)
        if n is not None:
            mxn = n if mxn is None else max(mxn, n)
        d += timedelta(days=1)
    primeras, desde = primeras_heladas(series_e, ini_temp.year)
    ok = [p for p in primeras if p is not None and p >= 0]
    ph = None
    if len([p for p in primeras if p is not None]) >= MIN_ANIOS_SD and len(ok) >= len([p for p in primeras if p is not None]) / 2:
        m = int(round(statistics.median(ok)))
        ph = (date(2001, 7, 1) + timedelta(days=m)).strftime("%m-%d")
    return {"mn": r1(mn / 10) if mn is not None else None, "mx": r1(mx / 10) if mx is not None else None,
            "mxn": r1(mxn / 10) if mxn is not None else None, "ph": ph,
            "nph": len([p for p in primeras if p is not None])}, {"desde": desde, "h": primeras}


def primeras_heladas(series_e, temp_actual):
    """Primera helada (tn <= 0) de cada temporada completa anterior a la actual: días desde el 1 de julio, -1 si no
    heló, None si a la temporada le faltan más del 10 % de las mínimas de octubre a marzo."""
    anios = sorted(series_e)
    if not anios:
        return [], None
    desde = anios[0]
    out = []
    for a in range(desde, temp_actual):
        d0 = date(a, 7, 1)
        prim = None
        tot = falta = 0
        d = d0
        while d < date(a + 1, 7, 1):
            n = valor(series_e, d, 1)
            if date(a, 10, 1) <= d <= date(a + 1, 3, 31):
                tot += 1
                falta += n is None
            if prim is None and n is not None and n <= 0:
                prim = (d - d0).days
            d += timedelta(days=1)
        if tot and falta / tot > 0.10:
            out.append(None)
        else:
            out.append(prim if prim is not None else -1)
    # Fuera las temporadas vacías del principio (antes de que empiece la serie)
    while out and out[0] is None:
        out.pop(0)
        desde += 1
    return out, desde


def lluvia_modelos(mod_m, modelos_meta, f, ahora):
    vals = []
    for nom, s in (mod_m or {}).items():
        meta = (modelos_meta or {}).get(nom) or {}
        run = A.run_de(meta.get("run"))
        if not run or (ahora - run).total_seconds() > MAX_RUN_H * 3600:
            continue
        try:
            i = (f - date.fromisoformat(s["f"])).days
            v = s["ll"][i] if 0 <= i < len(s["ll"]) else None
        except (KeyError, ValueError, TypeError):
            v = None
        if v is not None:
            vals.append(float(v))
    if not vals:
        return None
    return [r1(statistics.median(vals)), r1(min(vals)), r1(max(vals)), len(vals)]


def dia_prev(pred_m, f):
    for d in ((pred_m or {}).get("d") or {}).get("dias") or []:
        if d.get("f") == f.isoformat():
            return d
    return None


def main():
    ahora = A.ahora_utc()
    mapa = (A.leer(A.MAPA) or {}).get("m") or {}
    if len(mapa) < 1500:
        A.log("El reparto municipio→estación tiene %d municipios; no se escribe nada." % len(mapa))
        return 1
    series = A.cargar_series(A.SERIES, set(mapa.values()))
    med = A.leer(A.MEDIDO)
    if med:
        A.poner_en_series(series, med)
    salidas, primeras_out, n_mun = {}, {}, 0
    for prov in PROVINCIAS:
        tz = tz_de(prov)
        hoy = ahora.astimezone(tz).date()
        f = hoy + timedelta(days=1)
        pred = A.web("prediccion/%s.json" % prov) or {}
        mods = A.web("modelos/%s.json" % prov) or {}
        pm, mm, meta = pred.get("municipios") or {}, mods.get("municipios") or {}, mods.get("modelos") or {}
        m_out, est_out, prim_out = {}, {}, {}
        for ine, p in sorted(pm.items()):
            dm, dh = dia_prev(p, f), dia_prev(p, hoy)
            if not dm or dm.get("tx") is None or dm.get("tn") is None:
                continue
            e = mapa.get(ine) or ((p.get("normc") or {}).get("est"))
            se = series.get(e) or {}
            snx, snn, sdx, sdn = normal_sd(se, f) if se else (None, None, None, None)
            nx = dm.get("cx") if dm.get("cx") is not None else snx
            nn = dm.get("cn") if dm.get("cn") is not None else snn
            # ¿Hoy ya está fuera de lo normal? (para avisar solo el primer día de cada episodio)
            fh = 0
            if dh and se:
                hnx, hnn, hsx, hsn = normal_sd(se, hoy)
                hnx = dh.get("cx") if dh.get("cx") is not None else hnx
                hnn = dh.get("cn") if dh.get("cn") is not None else hnn
                for v, n, s in ((dh.get("tx"), hnx, hsx), (dh.get("tn"), hnn, hsn)):
                    if v is not None and n is not None and abs(v - n) >= (max(UMBRAL_MIN, SIGMAS * s) if s is not None else UMBRAL_MIN):
                        fh = 1
            llh = lluvia_modelos(mm.get(ine), meta, hoy, ahora)
            fila = {
                "tx": dm["tx"], "tn": dm["tn"], "hx": dh.get("tx") if dh else None, "fh": fh,
                "llh": llh[0] if llh else None,
                "nx": r1(nx), "nn": r1(nn),
                "ux": r1(max(UMBRAL_MIN, SIGMAS * sdx)) if sdx is not None else UMBRAL_MIN,
                "un": r1(max(UMBRAL_MIN, SIGMAS * sdn)) if sdn is not None else UMBRAL_MIN,
                "ll": lluvia_modelos(mm.get(ine), meta, f, ahora),
                "e": e if se else None,
            }
            m_out[ine] = fila
            if se and e not in est_out:
                est_out[e], prim_out[e] = estado_estacion(se, hoy)
        n_mun += len(m_out)
        if m_out:
            salidas[prov] = {"v": 1, "version": VERSION, "prov": prov, "gen": ahora.strftime("%Y-%m-%dT%H:%MZ"),
                             "hoy": hoy.isoformat(), "f": f.isoformat(),
                             "nota": "°C y l/m²; reglas en claude/avisos-propios-fase1-prueba-2026-12-08.md",
                             "m": m_out, "est": est_out}
            primeras_out[prov] = {"v": 1, "prov": prov, "gen": ahora.strftime("%Y-%m-%dT%H:%MZ"),
                                  "nota": "primera helada de cada temporada: días desde el 1 de julio; -1, no heló; null, faltan datos",
                                  "est": prim_out}
    if n_mun < MIN_MUNICIPIOS:
        A.log("Solo %d municipios con previsión de mañana; no se escribe nada." % n_mun)
        return 1
    for prov, doc in salidas.items():
        A.escribir(os.path.join(SALIDA, prov + ".json"), doc)
        A.escribir(os.path.join(SALIDA, "primeras", prov + ".json"), primeras_out[prov])
    A.escribir(os.path.join(SALIDA, "estado.json"), {"version": VERSION, "gen": ahora.strftime("%Y-%m-%dT%H:%MZ"),
                                                     "provincias": len(salidas), "municipios": n_mun})
    A.log("propios: %d provincias, %d municipios" % (len(salidas), n_mun))
    return 0


if __name__ == "__main__":
    sys.exit(main())
