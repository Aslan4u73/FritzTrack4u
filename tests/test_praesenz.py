"""Tests fuer lisa/praesenz.py und lisa/praesenz_lesen.py - nur Platzhalter-Daten."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lisa"))
import praesenz as P  # noqa: E402
import praesenz_lesen as L  # noqa: E402

BOXEN = [("Master", "10.0.0.1", "Keller"), ("Kamin", "10.0.0.2", "Erdgeschoss"),
         ("Oben", "10.0.0.3", "1. Etage"), ("Dach", "10.0.0.4", "2. Etage")]
PERS = P.lade_personen([
    {"id": "anna", "name": "Anna", "macs": ["02:00:00:00:00:01"], "namen": ["iPhone von Anna"]},
    {"id": "ben", "name": "Ben", "macs": ["02:00:00:00:00:02"]},
])


def pos(anwesend, etage="Erdgeschoss", box="Kamin"):
    if not anwesend:
        return {"anwesend": False, "raum": "Abwesend", "etage": "-", "etage_nr": -1, "box": None, "signal": None, "vektor": {}}
    return {"anwesend": True, "raum": etage, "etage": etage, "etage_nr": 1, "box": box, "signal": 60, "vektor": {box: 60}}


class Erkennen(unittest.TestCase):
    def test_mac(self):
        p, ueber = P.finde_person("02-00-00-00-00-02", None, PERS)
        self.assertEqual((p.id, ueber), ("ben", "mac"))

    def test_name_bei_neuer_privater_mac(self):
        p, ueber = P.finde_person("6A:11:22:33:44:55", "iPhone-von-Anna", PERS)
        self.assertEqual((p.id, ueber), ("anna", "name"))

    def test_fremd(self):
        self.assertEqual(P.finde_person("6A:11:22:33:44:55", "iPhone", PERS), (None, None))

    def test_mehrdeutiger_name_nur_per_mac(self):
        beide = PERS + [P.Person("eva", "Eva", namen=["iPhone-von-Anna"])]
        self.assertEqual(P.finde_person("6A:11:22:33:44:55", "iPhone von Anna", beide), (None, None))
        self.assertEqual(P.finde_person("02:00:00:00:00:02", "iPhone von Anna", beide), (PERS[1], "mac"))

    def test_mehrdeutige_mac(self):
        beide = PERS + [P.Person("eva", "Eva", macs=["02-00-00-00-00-01"])]
        self.assertEqual(P.finde_person("02:00:00:00:00:01", None, beide), (None, None))

    def test_zuordnen_bestes_signal_je_box(self):
        info = [("Kamin", {"02:00:00:00:00:01": 40, "6A:00:00:00:00:09": 70}), ("Oben", {"6A:00:00:00:00:09": 20})]
        t = P.zuordnen(info, {"6A:00:00:00:00:09": "iPhone von Anna"}, PERS)
        self.assertEqual(t["anna"]["vektor"], {"Kamin": 70, "Oben": 20})
        self.assertEqual(t["anna"]["ueber"], "mac")
        self.assertNotIn("ben", t)


class Halten(unittest.TestCase):
    def test_kurzer_standby_bleibt_zuhause(self):
        h = P.Halter(600)
        self.assertTrue(h.schritt("anna", pos(True), 1000)["zuhause"])
        o = h.schritt("anna", pos(False), 1500)
        self.assertTrue(o["zuhause"]); self.assertTrue(o["gehalten"]); self.assertEqual(o["etage"], "Erdgeschoss")

    def test_nach_frist_weg_seit_letzter_sichtung(self):
        h = P.Halter(600)
        h.schritt("anna", pos(True), 1000)
        o = h.schritt("anna", pos(False), 1700)
        self.assertFalse(o["zuhause"]); self.assertFalse(o["gehalten"])
        self.assertEqual(o["seit"], P.iso(1000))

    def test_nie_gesehen_ist_weg(self):
        self.assertFalse(P.Halter(600).schritt("ben", pos(False), 1000)["zuhause"])

    def test_boxen_stumm_haelt_ohne_uhr(self):
        h = P.Halter(600)
        h.schritt("anna", pos(True), 1000)
        self.assertTrue(h.ohne_messung("anna", pos(False))["zuhause"])
        self.assertFalse(h.ohne_messung("ben", pos(False))["zuhause"])

    def test_speichern_laden(self):
        h = P.Halter(600); h.schritt("anna", pos(True), 1000)
        h2 = P.Halter(600); h2.laden(h.speichern())
        self.assertTrue(h2.schritt("anna", pos(False), 1200)["zuhause"])

    def test_ausfall_pausiert_nur_die_betroffene_frist(self):
        h = P.Halter(600)
        h.schritt("anna", pos(True), 1000)
        h.schritt("ben", pos(True, "Keller", "Master"), 1000)
        h.schritt("anna", pos(False), 1100, boxen_ok=["Master"])
        self.assertFalse(h.schritt("ben", pos(False), 1800, boxen_ok=["Master"])["zuhause"])
        self.assertTrue(h.schritt("anna", pos(False), 1800, boxen_ok=[])["gehalten"])
        h2 = P.Halter(600)
        h2.laden(h.speichern(), jetzt=2000)
        o = h2.schritt("anna", pos(False), 2100, boxen_ok=["Kamin"])
        self.assertTrue(o["gehalten"])
        self.assertEqual(o["zuletzt_gesehen"], P.iso(1000))
        self.assertTrue(h2.schritt("anna", pos(False), 2599)["zuhause"])
        self.assertFalse(h2.schritt("anna", pos(False), 2600)["zuhause"])

    def test_neue_sichtung_trotz_boxausfall(self):
        h = P.Halter(600)
        h.schritt("anna", pos(True), 1000)
        o = h.schritt("anna", pos(True, "Keller", "Master"), 1100, boxen_ok=["Master"])
        self.assertEqual((o["box"], o["gehalten"]), ("Master", False))

    def test_neustart_verwirft_defekte_eintraege_einzeln(self):
        h = P.Halter(600)
        h.schritt("anna", pos(True), 1000)
        daten = h.speichern()
        for i, fehler in enumerate([{"zuletzt": "1000"}, {"seit": float("nan")}, {"pos": {}},
                                    {"pos": dict(pos(True), signal="alt")},
                                    {"zuletzt": 9000}, {"pos": {"anwesend": True}}]):
            daten[str(i)] = dict(daten["anna"], **fehler)
        h2 = P.Halter(600)
        with self.assertLogs(level="WARNING"):
            h2.laden(daten, jetzt=1100)
        self.assertTrue(h2.schritt("anna", pos(False), 1200)["zuhause"])
        for pid in set(daten) - {"anna"}:
            self.assertFalse(h2.schritt(pid, pos(False), 1200)["zuhause"])

    def test_neustart_nach_frist_ohne_messung(self):
        h = P.Halter(600)
        h.schritt("anna", pos(True), 1000)
        h2 = P.Halter(600)
        h2.laden(h.speichern(), jetzt=1600)
        self.assertFalse(h2.ohne_messung("anna", pos(False))["zuhause"])
        self.assertEqual(h2.schritt("anna", pos(True), 1700)["seit"], P.iso(1700))

    def test_zwei_geraete_kein_etagenflackern(self):
        h = P.Halter(600)
        h.schritt("anna", pos(True), 1000)
        oben = dict(pos(True, "1. Etage", "Oben"), etage_nr=2, signal=61, vektor={"Kamin": 60, "Oben": 61})
        self.assertEqual(h.schritt("anna", oben, 1010)["box"], "Kamin")
        h.schritt("anna", pos(True), 1020)
        self.assertEqual(h.schritt("anna", oben, 1030)["etage_nr"], 1)
        self.assertEqual(h.schritt("anna", oben, 1040)["etage_nr"], 2)
        gleich = dict(pos(True), vektor={"Kamin": 60, "Oben": 60})
        for jetzt in (1050, 1060):
            self.assertEqual(h.schritt("anna", gleich, jetzt)["box"], "Oben")
        self.assertEqual(h.schritt("anna", pos(True), 1070)["box"], "Kamin")

    def test_zeitpunkt_null(self):
        h = P.Halter(600)
        h.schritt("anna", pos(True), 0)
        self.assertTrue(h.schritt("anna", pos(False), 599)["gehalten"])
        o = h.schritt("anna", pos(False), 600)
        self.assertFalse(o["zuhause"])
        self.assertEqual(P.datetime.fromisoformat(o["seit"]).timestamp(), 0)


class Feed(unittest.TestCase):
    def test_stockwerknummer_ohne_keller(self):
        st = {"anna": P.Halter().schritt("anna", pos(True), 0)}
        f = P.feed(PERS, st, BOXEN[1:], ["Kamin"], 60, jetzt=0)
        self.assertEqual(f["stockwerke"][0]["nr"], 1)
        self.assertEqual(P.datetime.fromisoformat(f["stand"]).timestamp(), 0)

    def test_feed_ohne_mac_und_ip(self):
        h = P.Halter(600)
        st = {"anna": h.schritt("anna", pos(True), 1000), "ben": h.schritt("ben", pos(False), 1000)}
        f = P.feed(PERS, st, BOXEN, ["Master", "Kamin"], 60, 3, jetzt=1000)
        txt = str(f)
        self.assertNotIn("02:00", txt); self.assertNotIn("10.0.0", txt)
        self.assertEqual(f["zuhause_anzahl"], 1)
        self.assertEqual([s["name"] for s in f["stockwerke"]], ["Keller", "Erdgeschoss", "1. Etage", "2. Etage"])
        self.assertEqual(f["stockwerke"][1]["personen"], ["anna"])
        self.assertIsNone(f["personen"][1]["stockwerk"])


    def test_feed_geraet_getrennt(self):
        pers = P.lade_personen([{"id": "anna", "name": "Anna"}, {"id": "tab", "name": "Tablet", "art": "geraet"}])
        h = P.Halter(600)
        st = {"anna": h.schritt("anna", pos(True), 1000), "tab": h.schritt("tab", pos(True), 1000)}
        f = P.feed(pers, st, BOXEN, ["Kamin"], 60, jetzt=1000)
        self.assertEqual(f["zuhause_anzahl"], 1); self.assertEqual(f["stockwerke"][1]["personen"], ["anna"])
        self.assertEqual([g["id"] for g in f["geraete"]], ["tab"])


class BoardLeser(unittest.TestCase):
    def sensor(self, pid="anna", zeit="2026-12-13T00:00:00Z", **attrs):
        return {"entity_id": L.PREFIX + pid, "state": "Erdgeschoss", "last_reported": zeit,
                "attributes": dict({"zuhause": True, "etage_nr": 1, "etage": "Erdgeschoss"}, **attrs)}

    def test_unverfuegbar_und_ausfall_sind_keine_messungen(self):
        jetzt = P.datetime(2026, 12, 13, tzinfo=P.timezone.utc).timestamp()
        for state in ("unknown", "unavailable", None):
            s = dict(self.sensor(), state=state)
            self.assertFalse(L.aus_states([s], jetzt)["frisch"])
        s = self.sensor(gehalten=True, boxen_befragt=[])
        f = L.aus_states([s], jetzt)
        self.assertFalse(f["frisch"])
        self.assertTrue(f["personen"][0]["gehalten"])

    def test_alte_person_neben_frischer(self):
        jetzt = P.datetime(2026, 12, 13, tzinfo=P.timezone.utc).timestamp()
        f = L.aus_states([self.sensor(), self.sensor("ben", "2026-12-12T23:49:59Z")], jetzt)
        self.assertTrue(f["frisch"])
        self.assertFalse(f["personen"][1]["verfuegbar"])
        self.assertEqual(f["zuhause_anzahl"], 1)
        self.assertEqual(f["stockwerke"][1]["personen"], ["anna"])

    def test_ha_neustart_alte_sichtung_neu_gemeldet(self):
        jetzt = P.datetime(2026, 12, 13, tzinfo=P.timezone.utc).timestamp()
        s = self.sensor(zuletzt_gesehen="2026-12-12T21:00:00+01:00", gehalten=False)
        f = L.aus_states([s], jetzt)
        self.assertFalse(f["frisch"])
        self.assertEqual(f["zuhause_anzahl"], 0)

    def test_ausgefallene_letzte_box_bleibt_gehalten(self):
        jetzt = P.datetime(2026, 12, 13, tzinfo=P.timezone.utc).timestamp()
        s = self.sensor(gehalten=True, box="Kamin", boxen_befragt=["Master"])
        f = L.aus_states([s], jetzt)
        self.assertFalse(f["frisch"])
        self.assertTrue(f["personen"][0]["gehalten"])

    def test_zeitstempel_und_zeitzonen(self):
        jetzt = P.datetime(2026, 12, 13, tzinfo=P.timezone.utc).timestamp()
        for zeit in ("2026-12-13T01:00:00+01:00", "2026-12-12T19:00:00-05:00", "2026-12-13T00:00:00"):
            self.assertEqual(L.aus_states([self.sensor(zeit=zeit)], jetzt)["alter_s"], 0)
        for zeit in ("2026-12-14T00:00:00Z", "ungueltig", None):
            self.assertFalse(L.aus_states([self.sensor(zeit=zeit)], jetzt)["frisch"])
        s = dict(self.sensor(zeit=None), last_updated="1970-01-01T00:00:00Z")
        self.assertEqual(L.aus_states([s], jetzt=0)["alter_s"], 0)

    def test_textattribute(self):
        jetzt = P.datetime(2026, 12, 13, tzinfo=P.timezone.utc).timestamp()
        f = L.aus_states([self.sensor(etage_nr="1"), self.sensor("ben", zuhause="false", gehalten="0")], jetzt)
        self.assertEqual(f["zuhause_anzahl"], 1)
        self.assertFalse(f["personen"][1]["gehalten"])
        self.assertEqual(f["stockwerke"][1]["personen"], ["anna"])

    def test_ein_defekter_eintrag_verliert_nicht_alle(self):
        states = [None, {"entity_id": None}, dict(self.sensor("ben"), attributes=["x"]), self.sensor()]
        f = L.lies(lambda _: states, P.datetime(2026, 12, 13, tzinfo=P.timezone.utc).timestamp())
        self.assertEqual(f["zuhause_anzahl"], 1)

    def test_aus_ha_states(self):
        states = [
            {"entity_id": L.PREFIX + "anna", "state": "Erdgeschoss", "last_reported": "2026-12-13T00:00:00+00:00",
             "last_changed": "2026-12-12T20:00:00+00:00",
             "attributes": {"friendly_name": "FritzBox Personen-GPS Position Anna", "anwesend": True, "zuhause": True,
                            "etage": "Erdgeschoss", "etage_nr": 1, "box": "Kamin", "dbm": 55, "signal_pct": 55,
                            "erkannt_ueber": "name", "gehalten": False}},
            {"entity_id": L.PREFIX + "ben", "state": "Abwesend", "last_reported": "2026-12-12T23:59:00+00:00",
             "attributes": {"friendly_name": "FritzBox Personen-GPS Position Ben", "anwesend": False, "etage": "-",
                            "etage_nr": -1}},
            {"entity_id": L.GAESTE, "state": "2", "attributes": {}},
            {"entity_id": "light.x", "state": "on", "attributes": {}},
        ]
        jetzt = P.datetime(2026, 12, 13, 0, 1, tzinfo=P.timezone.utc).timestamp()
        f = L.aus_states(states, jetzt)
        self.assertTrue(f["frisch"]); self.assertEqual(f["alter_s"], 60)
        self.assertEqual(f["zuhause_anzahl"], 1); self.assertEqual(f["gaeste_anzahl"], 2)
        self.assertEqual(f["personen"][0]["name"], "Anna")
        self.assertEqual(f["stockwerke"][1]["personen"], ["anna"])
        self.assertIsNone(f["personen"][1]["stockwerk"])

    def test_geraet_ist_keine_person(self):
        t = "2026-12-13T00:00:00+00:00"
        s = [{"entity_id": L.PREFIX + "tablet", "state": "Erdgeschoss", "last_reported": t,
              "attributes": {"zuhause": True, "etage": "Erdgeschoss", "etage_nr": 1, "art": "geraet"}},
             {"entity_id": L.PREFIX + "anna", "state": "Erdgeschoss", "last_reported": t,
              "attributes": {"zuhause": True, "etage": "Erdgeschoss", "etage_nr": 1}}]
        f = L.aus_states(s, P.datetime(2026, 12, 13, 0, 1, tzinfo=P.timezone.utc).timestamp())
        self.assertEqual([p["id"] for p in f["personen"]], ["anna"])
        self.assertEqual([g["id"] for g in f["geraete"]], ["tablet"])
        self.assertEqual(f["zuhause_anzahl"], 1); self.assertEqual(f["stockwerke"][1]["personen"], ["anna"])

    def test_alt_ist_nicht_frisch(self):
        s = [{"entity_id": L.PREFIX + "a", "state": "x", "last_reported": "2026-12-13T00:00:00+00:00", "attributes": {}}]
        f = L.aus_states(s, P.datetime(2026, 12, 13, 1, 0, tzinfo=P.timezone.utc).timestamp())
        self.assertFalse(f["frisch"])

    def test_fehler_bricht_board_nicht(self):
        def kaputt(_p):
            raise OSError("weg")
        self.assertFalse(L.lies(kaputt)["frisch"])


if __name__ == "__main__":
    unittest.main()


NETMONI = {"sampling_interval": 5000, "connections": [{"connected": True}],
           "sync_groups": [{"downstream": 1000000000, "upstream": 500000000,
                            "ds_bps_curr": [12500000, 250000], "ds_guest_bps_curr": [125000, 0], "ds_mc_bps_curr": [0, 0],
                            "us_realtime_bps_curr": [1000, 0], "us_important_bps_curr": [0, 0],
                            "us_default_bps_curr": [6249000, 125000], "us_background_bps_curr": [0, 0]}]}
NETDEV = {"active": [
    {"name": "Konsole-1", "type": "ethernet", "port": "LAN 2 mit 1 Gbit/s ", "state": {"class": "globe_online"},
     "properties": [], "mac": "02:00:00:00:00:09", "ipv4": {"ip": "10.0.0.9"}},
    {"name": "Fernseher-1", "type": "wlan", "port": "WLAN", "state": {"class": "led_green"},
     "properties": [{"txt": "2,4 GHz, 78 / 1 Mbit/s"}]}],
    "passive": [{"name": "Tablet-1", "type": "wlan", "state": {"class": ""}}]}
NETZ_CFG = [{"id": "konsole", "name": "Konsole", "namen": ["Konsole 1"]},
            {"id": "tv", "name": "TV", "namen": ["Fernseher-1"]},
            {"id": "tablet", "name": "Tablet", "namen": ["Tablet-1"]},
            {"id": "pc", "name": "PC", "namen": ["Gibtsnicht"]}]


class Netz(unittest.TestCase):
    def test_leitung_neuester_wert_vorn_und_mbit(self):
        n = P.netz_auswerten(NETMONI, NETDEV, NETZ_CFG, jetzt=1_000_000)["leitung"]
        self.assertEqual(n["down_mbit"], 101.0)   # (12.5 MB/s + 0.125 MB/s Gast) * 8
        self.assertEqual(n["up_mbit"], 50.0)
        self.assertEqual((n["down_max_mbit"], n["up_max_mbit"]), (1000, 500))
        self.assertEqual(n["down_pct"], 10.1)
        self.assertEqual(n["verlauf_down_mbit"], [2.0, 101.0])  # aelteste zuerst
        self.assertEqual(n["takt_s"], 5)

    def test_geraete_ohne_mac_ip(self):
        f = P.netz_auswerten(NETMONI, NETDEV, NETZ_CFG, jetzt=1_000_000)
        g = {x["id"]: x for x in f["geraete"]}
        self.assertEqual((g["konsole"]["online"], g["konsole"]["verbindung"], g["konsole"]["link_mbit"]), (True, "LAN", 1000))
        self.assertEqual((g["tv"]["online"], g["tv"]["verbindung"], g["tv"]["link_mbit"]), (True, "WLAN 2,4 GHz", 78))
        self.assertEqual((g["tablet"]["online"], g["tablet"]["bekannt"]), (False, True))
        self.assertEqual((g["pc"]["online"], g["pc"]["bekannt"]), (False, False))
        import json
        txt = json.dumps(f)
        self.assertNotIn("02:00", txt); self.assertNotIn("10.0.0", txt)

    def test_kaputter_monitor_legt_geraete_nicht_lahm(self):
        f = P.netz_auswerten({"sync_groups": []}, NETDEV, NETZ_CFG, jetzt=1_000_000)
        self.assertIsNone(f["leitung"])
        self.assertEqual(len(f["geraete"]), 4)

    def test_leser_netz_frisch_und_alt(self):
        jetzt = 1_800_000_000
        attr = P.netz_auswerten(NETMONI, NETDEV, NETZ_CFG, jetzt=jetzt)
        st = {"entity_id": L.NETZ, "state": "101.0", "attributes": attr,
              "last_reported": L._iso(jetzt - 30)}
        n = L.aus_states([st], jetzt=jetzt)["netz"]
        self.assertTrue(n["frisch"]); self.assertEqual(n["leitung"]["down_mbit"], 101.0)
        self.assertEqual(len(n["geraete"]), 4)
        st["last_reported"] = L._iso(jetzt - 900)
        n = L.aus_states([st], jetzt=jetzt)["netz"]
        self.assertFalse(n["frisch"]); self.assertIsNone(n["leitung"]); self.assertEqual(n["geraete"], [])

    def test_leser_ohne_netz_sensor(self):
        self.assertIsNone(L.aus_states([], jetzt=1_800_000_000)["netz"])


class NetzVerkehr(unittest.TestCase):
    def test_verkehr_je_geraet(self):
        v = {"konsole": {"down_mbit": 42.0, "up_mbit": 3.0, "spitze_mbit": 50.0, "verlauf_mbit": [1.0, 45.0]}}
        f = P.netz_auswerten(NETMONI, NETDEV, NETZ_CFG, jetzt=1_000_000, verkehr=v)
        g = {x["id"]: x for x in f["geraete"]}
        self.assertTrue(f["verkehr_je_geraet"])
        self.assertEqual(g["konsole"]["down_mbit"], 42.0)
        self.assertEqual(g["tv"]["down_mbit"], 0.0)        # gemessen, aber still

    def test_ohne_mitschnitt_none(self):
        f = P.netz_auswerten(NETMONI, NETDEV, NETZ_CFG, jetzt=1_000_000)
        self.assertFalse(f["verkehr_je_geraet"])
        self.assertIsNone(f["geraete"][0]["down_mbit"])
