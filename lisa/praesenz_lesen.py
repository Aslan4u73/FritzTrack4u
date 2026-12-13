#!/usr/bin/env python3
"""Board-Seite: Anwesenheit aus Home Assistant lesen -> schlanker Feed.

Fuer den LISA-Board-Server (C-3PO ~/lisa-board). Nur lesend, nur Standardbibliothek.
Quelle sind die MQTT-Sensoren von fritzgps (R2D2):
    sensor.fritzbox_personen_gps_position_<id>
    sensor.fritzbox_personen_gps_gaeste_im_haus

Einbau im Board (Beispiel, server.py hat ha(pfad) schon):
    import praesenz_lesen
    praesenz_lesen.lies(lambda pfad: ha(pfad, timeout=5))   # -> dict, als /praesenz.json ausliefern

Schnittstelle: siehe SCHNITTSTELLE-BOARD.md im Repo fritztrack4u.
"""
import time
from datetime import datetime, timezone

SCHEMA = "fritztrack4u.praesenz/1"
PREFIX = "sensor.fritzbox_personen_gps_position_"
GAESTE = "sensor.fritzbox_personen_gps_gaeste_im_haus"
NETZ = "sensor.fritzbox_personen_gps_internet_leitung"  # ab fritzgps 7.1
NETZ_FRISCH_S = 420  # Daemon taktet bei leerem Haus alle 300 s
# Stockwerke von unten nach oben; Nummern wie etage_nr in fritzgps.
STOCKWERKE = [(0, "Keller"), (1, "Erdgeschoss"), (2, "1. Etage"), (3, "2. Etage")]
FRISCH_S = 600  # aelter als 10 Min ohne Meldung = Messung steht


def _ts(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).astimezone().isoformat(timespec="seconds") if ts is not None else None


def _wahr(wert):
    return str(wert).strip().lower() in ("true", "1", "on")


def aus_states(states, jetzt=None, stockwerke=STOCKWERKE, frisch_s=FRISCH_S):
    """states: Liste wie GET /api/states (oder nur die passenden Eintraege)."""
    jetzt = time.time() if jetzt is None else jetzt
    personen, gaeste, neueste, netz = [], None, None, None
    for s in states:
        if not isinstance(s, dict) or not isinstance(s.get("entity_id"), str):
            continue
        e = s["entity_id"]
        if e == GAESTE:
            try:
                gaeste = int(s.get("state"))
            except (TypeError, ValueError, OverflowError):
                gaeste = None
            continue
        if e == NETZ:
            netz = _netz(s, jetzt)
            continue
        if not e.startswith(PREFIX):
            continue
        a = s.get("attributes", {})
        pid = e[len(PREFIX):]
        if not pid or not isinstance(a, dict):
            continue
        gemeldet = _ts(s.get("last_reported"))
        if gemeldet is None:
            gemeldet = _ts(s.get("last_updated"))
        da = _wahr(a.get("zuhause", a.get("anwesend")))
        gehalten = da and _wahr(a.get("gehalten"))
        gueltig = (s.get("state") not in (None, "unknown", "unavailable")
                   and gemeldet is not None and 0 <= gemeldet <= jetzt)
        if gueltig and da and not gehalten and a.get("zuletzt_gesehen"):
            # HA kann beim Neustart eine alte MQTT-Sichtung erneut melden.
            gesehen = _ts(a["zuletzt_gesehen"])
            gueltig = gesehen is not None and 0 <= gesehen <= jetzt
            if gueltig:
                gemeldet = min(gemeldet, gesehen)
        boxen = a.get("boxen_befragt")
        messung = boxen is None or (isinstance(boxen, list) and boxen and (not gehalten or a.get("box") in boxen))
        if gueltig and messung and (neueste is None or gemeldet > neueste):
            neueste = gemeldet
        verfuegbar = gueltig and jetzt - gemeldet <= frisch_s
        zuhause = verfuegbar and da
        name = str(a.get("friendly_name") or pid)
        for vor in ("FritzBox Personen-GPS Position ", "Position "):
            if name.startswith(vor):
                name = name[len(vor):]
        sig = a.get("signal_pct", a.get("dbm"))
        nr = a.get("etage_nr")
        if isinstance(nr, str) and nr.isdecimal():
            nr = int(nr)
        personen.append({
            "id": pid, "name": name, "art": "geraet" if a.get("art") == "geraet" else "person", "zuhause": zuhause,
            "stockwerk": a.get("etage") if zuhause else None,
            "stockwerk_nr": nr if zuhause else None,
            "raum": a.get("raum") if zuhause else None,
            "box": a.get("box") if zuhause else None,
            "signal_pct": sig if zuhause else None,
            "gehalten": zuhause and gehalten,
            "erkannt_ueber": a.get("erkannt_ueber"),
            "seit": a.get("seit") or s.get("last_changed"),
            "zuletzt_gesehen": a.get("zuletzt_gesehen"),
            "verfuegbar": verfuegbar,
        })
    personen.sort(key=lambda p: p["id"])
    # art "geraet" (z. B. Familien-iPad, ab fritzgps v7): gemessen, aber keine Person
    geraete = [p for p in personen if p["art"] == "geraet"]
    personen = [p for p in personen if p["art"] != "geraet"]
    sw = [{"nr": nr, "name": n, "personen": [p["id"] for p in personen if p["zuhause"] and p["stockwerk_nr"] == nr]}
          for nr, n in stockwerke]
    alter = round(jetzt - neueste) if neueste is not None else None
    return {
        "schema": SCHEMA,
        "stand": _iso(neueste),
        "alter_s": alter,
        "frisch": neueste is not None and jetzt - neueste <= frisch_s,
        "quelle": "home-assistant:" + PREFIX + "* (fritzgps auf R2D2)",
        "zuhause_anzahl": sum(1 for p in personen if p["zuhause"]),
        "stockwerke": sw,
        "personen": personen,
        "geraete": geraete,
        "gaeste_anzahl": gaeste,
        "netz": netz,
    }


def _netz(s, jetzt):
    """Internet-Leitung (ganze Leitung, nicht je Geraet) + Netzgeraete online/offline."""
    a = s.get("attributes")
    if not isinstance(a, dict):
        return None
    gemeldet = _ts(s.get("last_reported")) or _ts(s.get("last_updated"))
    frisch = (s.get("state") not in (None, "unknown", "unavailable") and gemeldet is not None
              and 0 <= jetzt - gemeldet <= NETZ_FRISCH_S)
    leitung = a.get("leitung") if isinstance(a.get("leitung"), dict) else None
    verkehr = frisch and a.get("verkehr_je_geraet") is True
    geraete = []
    for g in a.get("geraete") or []:
        if frisch and isinstance(g, dict):
            daten = {k: g.get(k) for k in ("id", "name", "online", "verbindung", "link_mbit")}
            for k in ("down_mbit", "up_mbit", "spitze_mbit", "verlauf_mbit"):
                daten[k] = g.get(k) if verkehr else None
            geraete.append(daten)
    return {"stand": a.get("stand"), "frisch": frisch,
            "alter_s": round(jetzt - gemeldet) if gemeldet is not None else None,
            "leitung": leitung if frisch else None,
            "verkehr_je_geraet": verkehr, "geraete": geraete}


def lies(ha_get, jetzt=None):
    """ha_get(pfad) -> JSON (z. B. server.ha). Ein Aufruf GET /api/states."""
    try:
        return aus_states(ha_get("/api/states"), jetzt)
    except Exception as e:  # Board soll nie an der Anwesenheit sterben
        return {"schema": SCHEMA, "fehler": str(e)[:120], "frisch": False, "personen": [], "stockwerke": [],
                "zuhause_anzahl": None}


if __name__ == "__main__":
    # Probe auf C-3PO: python praesenz_lesen.py  (nutzt den HA-Zugang des Boards, gibt nur Zaehlungen aus)
    import json, os, sys, urllib.request
    sys.path.insert(0, "/var/www/html/lisa/backend"); os.chdir("/var/www/html/lisa/backend")
    from app.services import datenquellen_wirkung as d

    def ha(p):
        r = urllib.request.Request(d._ha_basis().rstrip("/") + p, headers={"Authorization": "Bearer " + d._ha_token()})
        return json.load(urllib.request.urlopen(r, timeout=10))
    t0 = time.monotonic(); f = lies(ha); dauer = time.monotonic() - t0
    if "--voll" in sys.argv:
        print(json.dumps(f, ensure_ascii=False, indent=1))
    else:
        print("frisch", f["frisch"], "| alter_s", f.get("alter_s"), "| personen", len(f["personen"]),
              "| zuhause", f["zuhause_anzahl"], "| je_stockwerk", [len(s["personen"]) for s in f["stockwerke"]],
              "| erkannt_ueber", sorted({p["erkannt_ueber"] or "-" for p in f["personen"]}),
              "| gaeste", f.get("gaeste_anzahl"), "| dauer_s", round(dauer, 2))
