"""Netzfeed und interne MAC-Zuordnung mit Platzhalterdaten."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lisa"))
import praesenz as P
import praesenz_lesen as L


CFG = [{"id": "a", "name": "Tablet", "namen": ["Test A", "---"]}]
A = "02:00:00:00:00:AA"
B = "02:00:00:00:00:BB"
HEIM = {"name": "test-a", "mac": A.lower().replace(":", "-"), "type": "ethernet",
        "state": {"class": "led_green"}, "ipv4": {"ip": "192.0.2.1"}, "ipv6": "2001:db8::1"}
ANDERES = dict(HEIM, mac=B, type="wlan")


class NetzFeed(unittest.TestCase):
    def test_gast_getrennt_von_heim_und_in_leitung_enthalten(self):
        monitor = {"sync_groups": [{"ds_bps_curr": [125000], "ds_guest_bps_curr": [250000]}]}
        for marker in ({"guest": True}, {"isGuest": "1"}, {"gast": 1}, {}):
            with self.subTest(marker=marker):
                dev = {"active": [dict(ANDERES, **marker), dict(HEIM, guest="0", isGuest="false")]}
                if not marker:
                    dev["guests"] = [{"mac": B}]
                self.assertEqual(P.netz_macs(dev, CFG), {A: "a"})
                feed = P.netz_auswerten(monitor, dev, CFG)
                self.assertEqual(feed["geraete"][0]["verbindung"], "LAN")
                self.assertEqual(feed["leitung"]["down_mbit"], 3.0)
                self.assertEqual(feed["leitung"]["gast_down_mbit"], 2.0)
                for adresse in (HEIM["mac"], A, B, "192.0.2.1", "2001:db8::1"):
                    self.assertNotIn(adresse, json.dumps(feed))

    def test_kein_treffer_bei_gast_leerem_namen_oder_kollision(self):
        doppelt = CFG + [{"id": "b", "namen": ["testa"]}]
        zweite = CFG + [{"id": "b", "namen": ["Test B"]}]
        for aktiv, cfg in (([dict(HEIM, guest=True)], CFG), ([dict(HEIM, name="!")], CFG),
                           ([HEIM], doppelt), ([HEIM, ANDERES], CFG),
                           ([HEIM, dict(HEIM, name="Test B", mac=A)], zweite)):
            with self.subTest(aktiv=aktiv, cfg=cfg):
                dev = {"active": aktiv}
                self.assertEqual(P.netz_macs(dev, cfg), {})
                for g in P.netz_auswerten({}, dev, cfg)["geraete"]:
                    self.assertFalse(g["bekannt"])
                    self.assertFalse(g["online"])

    def test_aktiv_vor_passiv(self):
        dev = {"active": [HEIM], "passive": [ANDERES]}
        self.assertEqual(P.netz_macs(dev, CFG), {A: "a"})
        self.assertTrue(P.netz_auswerten({}, dev, CFG)["geraete"][0]["online"])
        del dev["active"]
        self.assertEqual(P.netz_macs(dev, CFG), {B: "a"})
        self.assertFalse(P.netz_auswerten({}, dev, CFG)["geraete"][0]["online"])

    def test_leser_verkehr_nur_bei_aktiver_messung(self):
        jetzt = 1800000000
        werte = {"down_mbit": 1.0, "up_mbit": 2.0, "spitze_mbit": 4.0, "verlauf_mbit": [4.0, 3.0]}
        feed = P.netz_auswerten({}, {"active": [HEIM]}, CFG, jetzt, {"a": werte})
        sensor = {"state": "1", "last_reported": L._iso(jetzt), "attributes": feed}
        for aktiv in (True, False):
            feed["verkehr_je_geraet"] = aktiv
            netz = L._netz(sensor, jetzt)
            self.assertIs(netz["verkehr_je_geraet"], aktiv)
            self.assertEqual(netz["geraete"][0]["verbindung"], "LAN")
            for k, wert in werte.items():
                self.assertEqual(netz["geraete"][0][k], wert if aktiv else None)
