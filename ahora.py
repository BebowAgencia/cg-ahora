#!/usr/bin/env python3
"""ahora.py 1.0.0 — La temperatura de la última hora en cada municipio de la app de calentamientoglobal.es.

Qué hace, en cada pasada (cada media hora):
  1. Pide a AEMET OpenData la observación horaria de toda la red (/observacion/convencional/todas:
     las últimas horas de cada estación). Una sola llamada, con la clave AEMET_API_KEY.
  2. De cada estación se queda con su última temperatura («ta», la del instante en que acaba la hora «fint», en UTC).
  3. A cada municipio le pone la de SU estación: la misma que ya usa la app para «Medido hoy»
     (docs/lluvia_extra/<provincia>.json de temperaturas-mar-espana → municipios[ine].est.id).
     Ese reparto se guarda en mapa.json y se vuelve a leer una vez al día.
  4. Escribe docs/ahora.json:
       {"v":1, "gen":"…Z", "base":"2026-12-04T17:00:00Z", "m":{"30012":[9.4], "30039":[12.1,1], …}}
     «base» es la hora (UTC) de la medida más reciente de la red; cada municipio lleva [temperatura] si su
     medida es de esa hora, o [temperatura, horas de retraso] si es anterior. Con más de 3 h no sale.

Nunca inventa: si AEMET no responde o llegan muy pocas estaciones, no escribe nada y el fichero anterior
sigue ahí; la app mira la hora de la medida y, si es vieja, no la enseña como «ahora».
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

VERSION = "1.0.0"
API = "https://opendata.aemet.es/opendata/api/observacion/convencional/todas"
MAPA_URL = "https://davidbebow.github.io/temperaturas-mar-espana/lluvia_extra/%s.json"
PROVINCIAS = ["%02d" % i for i in range(1, 53)]
SALIDA = "docs/ahora.json"
MAPA = "mapa.json"
MAX_RETRASO_H = 3          # una medida con más horas de retraso que esto no se publica
MAPA_CADA_H = 24           # cada cuánto se vuelve a leer qué estación tiene cada municipio
MIN_ESTACIONES = 300       # con menos estaciones con dato, la pasada se da por mala
UA = {"User-Agent": "calentamientoglobal.es ahora/" + VERSION}


def traer(url, cabeceras=None, timeout=60):
    pet = urllib.request.Request(url, headers=dict(UA, **(cabeceras or {})))
    with urllib.request.urlopen(pet, timeout=timeout) as r:
        return r.read()


def texto(b):
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("latin-1")      # AEMET sirve los datos en ISO-8859-15


def observacion(clave):
    """La lista de filas horarias de toda la red, o None. AEMET responde primero con la dirección de los datos."""
    espera = 15
    for intento in range(5):
        try:
            sobre = json.loads(texto(traer(API, {"api_key": clave, "Accept": "application/json"})))
            if sobre.get("estado") == 200 and sobre.get("datos"):
                filas = json.loads(texto(traer(sobre["datos"], timeout=120)))
                if isinstance(filas, list) and filas:
                    return filas
                print("AEMET: datos vacíos")
            else:
                print("AEMET: estado %s %s" % (sobre.get("estado"), sobre.get("descripcion")))
                if sobre.get("estado") in (401, 403):
                    return None          # clave mala: no sirve insistir
        except urllib.error.HTTPError as e:
            print("AEMET: HTTP %s" % e.code)
            if e.code in (401, 403):
                return None
        except Exception as e:           # red, JSON a medias…
            print("AEMET: %s" % type(e).__name__)
        if intento < 4:
            time.sleep(espera)
            espera = min(espera * 2, 90)
    return None


def utc(fint):
    """'2026-12-04T17:00:00', '…Z', '…+00:00' o '…+0000' → datetime sin zona, en UTC."""
    s = str(fint).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    m = re.match(r"^(.*[+-]\d{2})(\d{2})$", s)
    if m and "T" in s and ":" not in s[-5:]:
        s = "%s:%s" % (m.group(1), m.group(2))
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        try:
            t = datetime.fromisoformat(s[:19])
        except ValueError:
            return None
    if t.tzinfo is not None:
        t = t.astimezone(timezone.utc).replace(tzinfo=None)
    return t


def num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def ultima_por_estacion(filas, ahora):
    """{idema: (hora UTC, temperatura)} con la medida más reciente de cada estación."""
    ult = {}
    for r in filas:
        if not isinstance(r, dict):
            continue
        idema = str(r.get("idema") or "").strip()
        t = utc(r.get("fint")) if r.get("fint") else None
        ta = num(r.get("ta"))
        if not idema or t is None or ta is None or not (-45 <= ta <= 55):
            continue
        if t > ahora + timedelta(minutes=10):     # una hora que aún no ha llegado: fila mala
            continue
        if idema not in ult or t > ult[idema][0]:
            ult[idema] = (t, ta)
    return ult


def leer(ruta):
    try:
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def mapa_municipios(ahora):
    """{ine: idema}. Se relee de la web una vez al día; lo que falle conserva lo que había."""
    viejo = leer(MAPA) or {}
    m = dict(viejo.get("m") or {})
    hecho = utc(viejo.get("gen")) if viejo.get("gen") else None
    if m and hecho and (ahora - hecho) < timedelta(hours=MAPA_CADA_H):
        return m
    bien = 0
    for p in PROVINCIAS:
        try:
            j = json.loads(texto(traer(MAPA_URL % p, timeout=40)))
        except Exception as e:
            print("mapa %s: %s" % (p, type(e).__name__))
            continue
        muni = j.get("municipios") or {}
        for ine in [k for k in m if k[:2] == p and k not in muni]:
            del m[ine]                           # municipio que ya no está en la lista
        for ine, x in muni.items():
            est = ((x or {}).get("est") or {}).get("id")
            if est:
                m[str(ine)] = str(est)
            else:
                m.pop(str(ine), None)
        bien += 1
    print("mapa: %d provincias leídas, %d municipios con estación" % (bien, len(m)))
    if bien:
        with open(MAPA, "w", encoding="utf-8") as f:
            json.dump({"gen": ahora.strftime("%Y-%m-%dT%H:%M:%SZ") if bien == len(PROVINCIAS) else viejo.get("gen"),
                       "m": dict(sorted(m.items()))}, f, ensure_ascii=False, separators=(",", ":"))
    return m


def construir(ult, mapa, ahora):
    base = max(t for t, _ in ult.values())
    muni = {}
    for ine, idema in sorted(mapa.items()):
        u = ult.get(idema)
        if not u:
            continue
        retraso = int(round((base - u[0]).total_seconds() / 3600))
        if retraso < 0 or retraso > MAX_RETRASO_H:
            continue
        muni[ine] = [round(u[1], 1)] if retraso == 0 else [round(u[1], 1), retraso]
    return {
        "v": 1,
        "gen": ahora.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "base": base.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "fuente": "AEMET OpenData · observación horaria (datos sin validar)",
        "estaciones": len(ult),
        "municipios": len(muni),
        "m": muni,
    }


def main():
    ahora = datetime.now(timezone.utc).replace(tzinfo=None)
    clave = os.environ.get("AEMET_API_KEY", "").strip()
    if not clave:
        print("Falta el secreto AEMET_API_KEY.")
        return 1
    mapa = mapa_municipios(ahora)
    if not mapa:
        print("No hay reparto de estaciones por municipio; no se escribe nada.")
        return 1
    filas = observacion(clave)
    if not filas:
        print("AEMET no ha dado la observación; se conserva el fichero anterior.")
        return 1
    ult = ultima_por_estacion(filas, ahora)
    if len(ult) < MIN_ESTACIONES:
        print("Solo %d estaciones con temperatura; se conserva el fichero anterior." % len(ult))
        return 1
    sal = construir(ult, mapa, ahora)
    if sal["municipios"] < 500:
        print("Solo %d municipios con dato; se conserva el fichero anterior." % sal["municipios"])
        return 1
    os.makedirs(os.path.dirname(SALIDA), exist_ok=True)
    with open(SALIDA + ".tmp", "w", encoding="utf-8") as f:
        json.dump(sal, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(SALIDA + ".tmp", SALIDA)
    print("Hecho: medida de las %s UTC, %d estaciones, %d municipios." % (sal["base"][11:16], sal["estaciones"], sal["municipios"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
