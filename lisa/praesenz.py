#!/usr/bin/env python3
"""Anwesenheits-Logik fuer fritzgps (R2D2) - nur Standardbibliothek, ohne Netz.

Drei Bausteine, einzeln testbar:
  1. Personen erkennen: per MAC ODER per FritzBox-Geraetename.
     iPhones/Android wechseln ihre private WLAN-Adresse; der Name, den die
     FritzBox fuer das Geraet fuehrt (z. B. "iPhone von X"), bleibt.
  2. Zeitbasiertes Halten: ein Handy, das kurz schlaeft (WLAN-Standby),
     gilt erst nach `abwesend_nach_s` ohne Sichtung als weg.
  3. Schlanker Feed ohne MAC-Adressen fuer den Board-Server.
"""
import logging
import re
import time
from datetime import datetime, timezone

SCHEMA = "fritztrack4u.praesenz/1"
ETAGE_NR = {"Keller": 0, "Erdgeschoss": 1, "1. Etage": 2, "2. Etage": 3, "unbekannt": -1}


def norm_name(s):
    """'iPhone-von-X' == 'iPhone von X' == 'iphonevonx'."""
    return re.sub(r"[^0-9a-z]", "", str(s or "").lower())


def norm_mac(s):
    return str(s or "").strip().upper().replace("-", ":")


def iso(ts):
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).astimezone().isoformat(timespec="seconds")


class Person:
    def __init__(self, pid, name, macs=(), namen=(), art="person"):
        self.id = pid
        self.name = name
        self.art = art if art in ("person", "geraet") else "person"
        self.macs = {norm_mac(m) for m in macs if m}
        self.namen = {norm_name(n) for n in namen if norm_name(n)}

    def __repr__(self):
        return "Person(%s)" % self.id


def lade_personen(liste):
    """liste: [{"id","name","macs":[...],"namen":[...],"art":"person"|"geraet"}] -> [Person].

    art "geraet" (z. B. ein Familien-iPad): wird gemessen, zaehlt aber nicht als Person.
    """
    out = []
    for p in liste or []:
        pid = p.get("id") or norm_name(p.get("name"))
        out.append(Person(pid, p.get("name") or pid, p.get("macs") or (), p.get("namen") or (), p.get("art") or "person"))
    return out


def finde_person(mac, geraetename, personen):
    """-> (Person, 'mac'|'name') oder (None, None). MAC hat Vorrang."""
    m = norm_mac(mac)
    treffer = [p for p in personen if m and m in p.macs]
    if treffer:
        return (treffer[0], "mac") if len(treffer) == 1 else (None, None)
    n = norm_name(geraetename)
    treffer = [p for p in personen if n and n in p.namen]
    return (treffer[0], "name") if len(treffer) == 1 else (None, None)


def _besser(a, b):
    """Signal a besser als b? None zaehlt als schlechtestes."""
    return (a if a is not None else -999) > (b if b is not None else -999)


def zuordnen(boxinfo, namen, personen):
    """boxinfo: [(boxname, {mac: signal})], namen: {MAC: Geraetename}.

    -> {person_id: {"vektor": {box: signal}, "ueber": "mac"|"name", "macs": set}}
    Mehrere Geraete einer Person (Handy + Uhr) werden je Box zum besten Signal
    zusammengefasst.
    """
    treffer = {}
    for box, geraete in boxinfo:
        for mac, sig in (geraete or {}).items():
            p, ueber = finde_person(mac, namen.get(norm_mac(mac)), personen)
            if not p:
                continue
            t = treffer.setdefault(p.id, {"vektor": {}, "ueber": ueber, "macs": set()})
            t["macs"].add(norm_mac(mac))
            if ueber == "mac":
                t["ueber"] = "mac"
            if box not in t["vektor"] or _besser(sig, t["vektor"][box]):
                t["vektor"][box] = sig
    return treffer


class Halter:
    """Zeitbasiertes Halten statt fester Zyklenzahl.

    zustand je Person: zuletzt_gesehen, seit (Beginn des aktuellen Zuhause-/
    Weg-Zustands), letzte Position.
    """

    def __init__(self, abwesend_nach_s=600):
        self.abwesend_nach_s = abwesend_nach_s
        self.z = {}

    def schritt(self, pid, pos, jetzt=None, boxen_ok=None):
        """pos: Positions-Dict mit 'anwesend' (True = in diesem Zyklus gesehen).

        -> Positions-Dict ergaenzt um zuhause, gehalten, zuletzt_gesehen, seit.
        """
        jetzt = time.time() if jetzt is None else jetzt
        if not pos.get("anwesend") and boxen_ok is not None:
            alt = self.z.get(pid, {})
            if not boxen_ok or (alt.get("zuhause") and alt["pos"].get("box") not in boxen_ok):
                return self.ohne_messung(pid, pos, jetzt)
        z = self.z.setdefault(pid, {"zuletzt": None, "seit": None, "zuhause": None, "pos": None})
        wechsel = z.pop("wechsel", None)
        if "pause_seit" in z:
            # Nur die Frist verschieben, nie den echten Sichtungszeitpunkt.
            z["frist_ab"] = z.get("frist_ab", z["zuletzt"]) + max(0, jetzt - z.pop("pause_seit"))
        if pos.get("anwesend"):
            if z["zuhause"] is not True:
                z["seit"] = jetzt
            else:
                # Bei parallelen Sichtungen muss die neue Etage zweimal staerker sein.
                alt = z["pos"]
                if alt.get("etage") != pos.get("etage") and alt.get("box") in pos.get("vektor", {}):
                    sig = pos["vektor"][alt["box"]]
                    besser = _besser(pos.get("signal"), sig)
                    if not besser or wechsel != pos["box"]:
                        if besser:
                            z["wechsel"] = pos["box"]
                        pos = dict(alt, signal=sig, vektor=pos["vektor"], erkannt_ueber=pos.get("erkannt_ueber"))
            z.pop("frist_ab", None)
            z.update(zuletzt=jetzt, zuhause=True, pos=dict(pos))
            out = dict(pos, gehalten=False)
        elif z["zuhause"] and jetzt - z.get("frist_ab", z["zuletzt"]) < self.abwesend_nach_s:
            out = dict(z["pos"], gehalten=True)
        else:
            if z["zuhause"] is not False:
                # Weg seit der letzten Sichtung (falls bekannt), sonst ab jetzt.
                z["seit"] = z["zuletzt"] if z["zuletzt"] is not None else jetzt
            z["zuhause"] = False
            out = dict(pos, gehalten=False)
        out["zuhause"] = bool(out.get("anwesend"))
        out["zuletzt_gesehen"] = iso(z["zuletzt"])
        out["seit"] = iso(z["seit"])
        return out


    def ohne_messung(self, pid, pos_leer, jetzt=None):
        """Kein Messwert der letzten Box: letzten Stand melden und Frist pausieren."""
        z = self.z.get(pid)
        if not z or not z["zuhause"] or not z["pos"]:
            out = dict(pos_leer, gehalten=False)
        else:
            z.setdefault("pause_seit", time.time() if jetzt is None else jetzt)
            z.pop("wechsel", None)
            out = dict(z["pos"], gehalten=True)
        out["zuhause"] = bool(out.get("anwesend"))
        out["zuletzt_gesehen"] = iso(z["zuletzt"]) if z else None
        out["seit"] = iso(z["seit"]) if z else None
        return out

    def speichern(self):
        """Zustand fuer einen Neustart (ohne MACs, nur Person-IDs)."""
        return {pid: {k: v for k, v in z.items()} for pid, z in self.z.items()}

    def laden(self, daten, jetzt=None):
        """Zustand nach Neustart uebernehmen; zu alte Sichtungen verfallen normal."""
        if not isinstance(daten, dict):
            raise ValueError("Ungueltige Halter-Datei")
        grenze = time.time() if jetzt is None else jetzt
        for pid, z in daten.items():
            if not self._gueltig(z, grenze):
                logging.warning("Ungueltigen Halter-Eintrag verworfen: %s", pid)
                continue
            z = dict(z)
            if (jetzt is not None and z["zuhause"] and "pause_seit" not in z
                    and jetzt - z.get("frist_ab", z["zuletzt"]) >= self.abwesend_nach_s):
                z.update(zuhause=False, seit=z["zuletzt"])
            self.z[pid] = z

    @staticmethod
    def _gueltig(z, jetzt):
        if not isinstance(z, dict) or not {"zuletzt", "seit", "zuhause", "pos"} <= z.keys():
            return False
        if type(z["zuhause"]) is not bool:
            return False
        for k in ("seit", "zuletzt", "pause_seit", "frist_ab"):
            if k not in z or (k == "zuletzt" and z[k] is None and not z["zuhause"]):
                continue
            if type(z[k]) not in (int, float) or not 0 <= z[k] <= jetzt:
                return False
        if not z["zuhause"]:
            return "pause_seit" not in z
        p = z["pos"]
        return (isinstance(p, dict) and p.get("anwesend") is True and isinstance(p.get("vektor"), dict)
                and all(isinstance(p.get(k), str) for k in ("raum", "etage", "box"))
                and type(p.get("etage_nr")) is int and "signal" in p
                and all(v is None or type(v) is int for v in [p["signal"], *p["vektor"].values()]))


def feed(personen, status, boxen, boxen_ok, takt_s, gaeste_anzahl=None, jetzt=None):
    """Schlanker Feed ohne MAC-Adressen.

    personen: [Person], status: {pid: Positions-Dict aus Halter.schritt},
    boxen: [(name, ip, etage)] in Stockwerk-Reihenfolge (ip wird nicht ausgegeben).
    """
    jetzt = time.time() if jetzt is None else jetzt
    stockwerke = []
    for name, _ip, etage in boxen:
        if not any(s["name"] == etage for s in stockwerke):
            stockwerke.append({"nr": ETAGE_NR.get(etage, -1), "name": etage, "boxen": [], "personen": []})
        next(s for s in stockwerke if s["name"] == etage)["boxen"].append(name)
    plist = []
    for p in personen:
        s = status.get(p.id) or {}
        e = {
            "id": p.id, "name": p.name, "art": p.art, "zuhause": bool(s.get("zuhause")),
            "stockwerk": s.get("etage") if s.get("zuhause") else None,
            "stockwerk_nr": s.get("etage_nr") if s.get("zuhause") else None,
            "raum": s.get("raum") if s.get("zuhause") else None,
            "box": s.get("box") if s.get("zuhause") else None,
            "signal_pct": s.get("signal") if s.get("zuhause") else None,
            "gehalten": bool(s.get("gehalten")),
            "erkannt_ueber": s.get("erkannt_ueber"),
            "seit": s.get("seit"), "zuletzt_gesehen": s.get("zuletzt_gesehen"),
        }
        plist.append(e)
        if e["zuhause"] and p.art == "person":
            for st in stockwerke:
                if st["name"] == e["stockwerk"]:
                    st["personen"].append(p.id)
    return {
        "schema": SCHEMA, "stand": iso(jetzt), "takt_s": takt_s,
        "boxen_konfiguriert": len(boxen), "boxen_ok": len(boxen_ok),
        "zuhause_anzahl": sum(1 for e in plist if e["zuhause"] and e["art"] == "person"),
        "stockwerke": stockwerke, "personen": [e for e in plist if e["art"] == "person"],
        "geraete": [e for e in plist if e["art"] == "geraet"], "gaeste_anzahl": gaeste_anzahl,
    }


# --- Internet-Leitung und Netzgeraete (ab fritzgps 7.1) -------------------
NETZ_SCHEMA = "fritztrack4u.netz/1"


def _mbit(bytes_pro_s):
    """FritzBox-Online-Monitor liefert Byte/s -> Mbit/s, 1 Nachkommastelle."""
    try:
        return round(float(bytes_pro_s) * 8 / 1e6, 1)
    except (TypeError, ValueError, OverflowError):
        return None


def _reihe(liste):
    return [x if isinstance(x, (int, float)) and x >= 0 else 0 for x in (liste or [])]


def _summe(*reihen):
    n = max((len(r) for r in reihen), default=0)
    return [sum(r[i] for r in reihen if i < len(r)) for i in range(n)]


def _link_mbit(geraet):
    """'5 GHz, 866 / 866 Mbit/s' oder 'LAN 3 mit 1 Gbit/s' -> Mbit/s (Verbindungsrate, nicht Verkehr)."""
    texte = [geraet.get("port") or ""] + [p.get("txt", "") for p in geraet.get("properties") or [] if isinstance(p, dict)]
    for t in texte:
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:/\s*\d+\s*)?(G|M)bit/s", t)
        if m:
            wert = float(m.group(1).replace(",", "."))
            return int(wert * 1000) if m.group(2) == "G" else int(wert)
    return None


def _verbindung(geraet):
    if geraet.get("type") == "ethernet":
        return "LAN"
    for p in geraet.get("properties") or []:
        m = re.search(r"(2,4|5|6)\s*GHz", p.get("txt", "") if isinstance(p, dict) else "")
        if m:
            return "WLAN " + m.group(1) + " GHz"
    return "WLAN" if geraet.get("type") == "wlan" else None


def _netz_treffer(netdev, geraete_cfg):
    """Eindeutige Heimnetztreffer je ID, fuer Anzeige und Mitschnitt gemeinsam."""
    ids = {}
    for cfg in geraete_cfg or []:
        for alias in cfg.get("namen") or []:
            name = norm_name(alias)
            if name and cfg.get("id"):
                ids.setdefault(name, set()).add(cfg["id"])

    dev = netdev or {}
    gaeste = {norm_mac(g.get("mac") if isinstance(g, dict) else g)
              for key in ("guest", "guests", "gast") if isinstance(dev.get(key), list)
              for g in dev[key]}
    zeilen = [(g, key == "active") for key in ("active", "passive")
              for g in dev.get(key) or [] if isinstance(g, dict)]
    heim = []
    for g, aktiv in zeilen:
        mac = norm_mac(g.get("mac"))
        if any(str(g.get(k) or "").strip().lower() not in ("", "0", "false", "no", "nein")
               for k in ("guest", "isGuest", "gast")):
            gaeste.add(mac)
        else:
            heim.append((g, aktiv, mac))

    kandidaten, mac_ids = {}, {}
    for g, aktiv, mac in heim:
        name = norm_name(g.get("name"))
        if name not in ids or (mac and mac in gaeste):
            continue
        if mac:
            mac_ids.setdefault(mac, set()).update(ids[name])
        if len(ids[name]) == 1:
            gid, = ids[name]
            kandidaten.setdefault(gid, []).append((g, aktiv, mac, name))

    treffer = {}
    for gid, gruppe in kandidaten.items():
        aktiv = gruppe[0][1]  # active steht vor passive
        namen = {}
        for g, an, mac, name in gruppe:
            if an == aktiv:
                namen.setdefault(name, []).append((g, mac))
        for eintraege in namen.values():
            g, mac = eintraege[0]
            if len(eintraege) > 1 and (not mac or any(m != mac for _, m in eintraege)):
                continue
            if not mac or len(mac_ids[mac]) == 1:
                treffer.setdefault(gid, []).append((g, aktiv, mac))
    return treffer


def netz_macs(netdev, geraete_cfg):
    """Normalisierte MAC -> konfigurierte Geraete-ID, nur intern."""
    return {mac: gid for gid, gruppe in _netz_treffer(netdev, geraete_cfg).items()
            for _, _, mac in gruppe if mac}


def netz_auswerten(netmoni, netdev, geraete_cfg, jetzt=None, verkehr=None):
    """Online-Monitor + Heimnetzliste der Master-Box -> Netz-Feed ohne MAC/IP.

    netmoni: data von data.lua page=netMoni; netdev: data von page=netDev;
    geraete_cfg: [{"id","name","namen":[FritzBox-Geraetenamen]}].
    verkehr: optional {id: {"down_mbit","up_mbit","spitze_mbit","verlauf_mbit"}} aus dem
    Mitschnitt-Zaehler (netz_zaehler.py); ohne ihn bleiben die Verkehrsfelder None.
    """
    jetzt = time.time() if jetzt is None else jetzt
    leitung = None
    try:
        sg = netmoni["sync_groups"][0]
        down = _summe(_reihe(sg.get("ds_bps_curr")), _reihe(sg.get("ds_guest_bps_curr")), _reihe(sg.get("ds_mc_bps_curr")))
        up = _summe(*(_reihe(sg.get(k)) for k in ("us_realtime_bps_curr", "us_important_bps_curr",
                                                  "us_default_bps_curr", "us_background_bps_curr")))
        down_max = round(sg["downstream"] / 1e6) if sg.get("downstream") else None
        up_max = round(sg["upstream"] / 1e6) if sg.get("upstream") else None
        d0, u0 = _mbit(down[0]) if down else None, _mbit(up[0]) if up else None
        verb = (netmoni.get("connections") or [{}])[0]
        leitung = {
            "online": bool(verb.get("connected")),
            "down_mbit": d0, "up_mbit": u0, "down_max_mbit": down_max, "up_max_mbit": up_max,
            "down_pct": round(100 * d0 / down_max, 1) if d0 is not None and down_max else None,
            "up_pct": round(100 * u0 / up_max, 1) if u0 is not None and up_max else None,
            # TR-064 weist das Gastnetz nicht getrennt aus -> unbekannt statt 0
            "gast_down_mbit": _mbit((_reihe(sg["ds_guest_bps_curr"]) or [0])[0]) if "ds_guest_bps_curr" in sg else None,
            # aelteste zuerst, damit das Board von links nach rechts zeichnen kann
            "verlauf_down_mbit": [_mbit(x) for x in reversed(down)],
            "verlauf_up_mbit": [_mbit(x) for x in reversed(up)],
            "takt_s": round((netmoni.get("sampling_interval") or 5000) / 1000),
        }
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError):
        leitung = None
    zuordnung = _netz_treffer(netdev, geraete_cfg)
    geraete = []
    for cfg in geraete_cfg or []:
        treffer = zuordnung.get(cfg.get("id"))
        g, aktiv, _ = treffer[0] if treffer else ({}, False, "")
        zustand = ((g.get("state") or {}).get("class") or "") if isinstance(g.get("state"), dict) else ""
        online = aktiv and (zustand.startswith("globe_online") or zustand == "led_green")
        v = (verkehr or {}).get(cfg.get("id")) if verkehr is not None else None
        if verkehr is not None and v is None:
            v = {"down_mbit": 0.0, "up_mbit": 0.0, "spitze_mbit": 0.0, "verlauf_mbit": []}
        geraete.append({
            "id": cfg.get("id"), "name": cfg.get("name"), "bekannt": bool(treffer), "online": online,
            "verbindung": _verbindung(g) if online else None,
            "link_mbit": _link_mbit(g) if online else None,
            "down_mbit": v["down_mbit"] if v else None, "up_mbit": v["up_mbit"] if v else None,
            "spitze_mbit": v["spitze_mbit"] if v else None, "verlauf_mbit": v["verlauf_mbit"] if v else None,
        })
    return {"schema": NETZ_SCHEMA, "stand": iso(jetzt), "leitung": leitung, "geraete": geraete,
            "verkehr_je_geraet": verkehr is not None}
