"""Netztakt ohne Box, Broker, lokale Konfiguration oder echte Adressen."""
import json
import signal
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, mock_open, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lisa"))
import fritzgps as F


IP = "192.0.2.9"
DEV = {"active": [{"name": "Test", "mac": "02:00:00:00:00:01"}], "passive": []}


class NetzTakt(unittest.TestCase):
    def setUp(self):
        cfg = {"master_ip": IP, "boxen": [["Test", IP, "EG"]], "personen": [],
               "abwesend_nach_s": 60, "netz_takt_s": 5, "netz_mitschnitt": {"aktiv": False},
               "netz_geraete": [{"id": "test", "namen": ["Test"]}]}
        self.enterContext(patch.dict(F.C, cfg, clear=True))
        self.enterContext(patch.dict(F._netdev_cache, {}, clear=True))
        self.enterContext(patch.object(F, "_mitschnitt", [None]))
        self.enterContext(patch("builtins.print"))
        # Takt-Tests brauchen nur eine Box-Antwort, den TR-064-Weg prueft test_online_monitor.py
        self.enterContext(patch.object(F, "_online_monitor", side_effect=lambda ip: F._data_lua(ip, "netMoni")))
        self.cl = Mock()
        self.cl.publish.return_value.rc = 0
        self.schreiben = F.schreibe_json_atomar
        self.datei = self.enterContext(patch.object(F, "schreibe_json_atomar"))
        self.lua = self.enterContext(patch.object(F, "_data_lua", side_effect=self.box))
        self.hosts = self.enterContext(patch.object(F, "_hostliste_laden",
                                                    side_effect=lambda ip: self.box(ip, "Hosts")))
        self.sekunde = 0
        self.abrufe = []

    def box(self, ip, page, extra=None):
        self.abrufe.append((self.sekunde, ip, page))
        if page == "Hosts":
            return DEV
        if page == "netMoni":
            return {"sync_groups": [{"ds_bps_curr": [125000]}]}
        raise AssertionError(page)

    def laufen(self, bis):
        halt = threading.Event()
        pausen = []

        def warten(s):
            pausen.append(s)
            self.sekunde += s
            if self.sekunde > bis or len(pausen) > 50:
                halt.set()

        with patch.object(F, "time", SimpleNamespace(monotonic=lambda: self.sekunde)), \
                patch.object(F.P.time, "time", side_effect=lambda: 100000 + self.sekunde), \
                patch.object(halt, "wait", side_effect=warten):
            F._netz_schleife(self.cl, halt)
        return pausen

    def test_config(self):
        for eingabe, erwartet in [({}, 5), ({"netz_takt_s": 1}, 3), ({"netz_takt_s": 7}, 7)]:
            cfg = dict(F.C, fritzbox={})
            del cfg["netz_takt_s"]
            cfg.update(eingabe)
            with patch("builtins.open", mock_open(read_data=json.dumps(cfg))):
                self.assertEqual(F.lade_config("test.json")["netz_takt_s"], erwartet)

    def test_heartbeat_und_verkehr_ohne_personenzyklus(self):
        m = F._mitschnitt[0] = Mock()
        m.verkehr.side_effect = lambda: {} if self.sekunde < 35 else {
            "test": {"down_mbit": 2, "up_mbit": 1, "spitze_mbit": 3, "verlauf_mbit": [2]}}
        self.assertEqual(self.laufen(65), [5] * 14)
        self.assertEqual([s for s, ip, p in self.abrufe if ip == IP and p == "netMoni"],
                         list(range(0, 66, 5)))
        self.assertEqual([s for s, ip, p in self.abrufe if p == "Hosts"], list(range(0, 61, 10)))
        self.assertNotIn("netDev", [p for s, ip, p in self.abrufe])
        self.assertEqual(m.cpu_pruefen.call_count, 2)
        self.assertEqual(m.verkehr.call_count, 14)
        feeds = [c.args[1] for c in self.datei.call_args_list if c.args[0] == F.NETZ_JSON]
        self.assertEqual([f["stand"] for f in feeds], [F.P.iso(100000+s) for s in (0, 30, 35, 65)])
        self.assertEqual(feeds[2]["geraete"][0]["down_mbit"], 2)
        self.assertEqual([c.args for c in self.cl.publish.call_args_list],
                         [paar for f in feeds for paar in (("fritzgps/netz/down", "1.0"),
                                                          ("fritzgps/netz/attr", json.dumps(f)))])

    def test_abweichender_takt_und_abfragedauer(self):
        F.C["netz_takt_s"] = 8
        def lesen(**kwargs):
            self.sekunde += 1
            return {"stand": self.sekunde, "leitung": None}
        with patch.object(F, "lies_netz", side_effect=lesen):
            self.assertEqual(self.laufen(30), [7, 7, 7, 5, 7])
        self.assertEqual([c.args[1]["stand"] for c in self.datei.call_args_list], [1, 31])
        self.assertEqual(self.cl.publish.call_args_list[0].args, ("fritzgps/netz/down", "unknown"))

    def test_fehler_und_erholung(self):
        self.lua.side_effect = [OSError(), OSError(), OSError(), {}, {}, {}]
        self.cl.publish.side_effect = [SimpleNamespace(rc=4), SimpleNamespace(rc=4),
                                       SimpleNamespace(rc=0), SimpleNamespace(rc=0)]
        self.assertEqual(self.laufen(95), [10, 20, 30, 30, 5, 5])
        self.assertEqual(self.cl.publish.call_count, 4)

    def test_leitung_geaendert_atomare_datei_wie_mqtt(self):
        self.datei.side_effect = self.schreiben
        self.lua.side_effect = [{}, {"sync_groups": [{"ds_bps_curr": [250000]}]}]
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as ordner:
            pfad = Path(ordner) / "netz.json"
            with patch.object(F, "NETZ_JSON", str(pfad)), patch.object(F.os, "replace", wraps=F.os.replace) as ersatz:
                self.laufen(5)
                self.assertEqual(ersatz.call_count, 2)
            self.assertEqual(list(Path(ordner).iterdir()), [pfad])
            self.assertEqual(json.loads(pfad.read_text(encoding="utf-8")),
                             json.loads(self.cl.publish.call_args.args[1]))
            self.assertEqual(self.cl.publish.call_args_list[-2].args, ("fritzgps/netz/down", "2.0"))

    def test_netdev_nach_fehler_geteilt_und_begrenzt(self):
        self.hosts.side_effect = [OSError(), DEV]
        with patch.object(F, "_namecache", {}), patch.object(F, "_namecache_ts", [None]), \
                patch.object(F, "time", SimpleNamespace(monotonic=lambda: self.sekunde)):
            self.assertFalse(F.refresh_namecache())
            self.sekunde = 9
            with self.assertRaises(ValueError):
                F._netdev(IP)
            self.sekunde = 10
            self.assertIs(F._netdev(IP), DEV)
            self.assertTrue(F.refresh_namecache())
            self.assertIn("Test", F._namecache.values())
        self.assertEqual(self.hosts.call_count, 2)
        self.lua.assert_not_called()

    def test_trocken_einmal_ohne_thread(self):
        with patch.object(F, "load_fp", return_value={}), patch.object(F, "sammle_alle", return_value=([], [])), \
                patch.object(F, "_namecache", {}), patch.object(F, "_namecache_ts", [None]), \
                patch.object(F, "_namen_aktuell", [False]), patch.object(threading, "Thread") as thread:
            F.trocken()
        thread.assert_not_called()
        self.assertEqual(self.abrufe, [(0, IP, "Hosts"), (0, IP, "netMoni")])
        self.datei.assert_not_called()

    def test_sigterm_waehrend_personenmessung(self):
        mqtt = Mock()
        mqtt.mqtt.client.Client.return_value = self.cl
        F.C.update(netz_takt_s=3, mqtt={"host": IP, "user": None, "passwort": None})
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        self.enterContext(patch.dict(sys.modules, {"paho": mqtt, "paho.mqtt": mqtt.mqtt,
                                                   "paho.mqtt.client": mqtt.mqtt.client}))
        self.enterContext(patch("builtins.open", side_effect=FileNotFoundError))
        for name in ("db_init", "cleanup_alt", "load_fp"):
            self.enterContext(patch.object(F, name))
        zweimal = threading.Event()
        leser = []
        abrufe = []

        def hostliste(ip):
            abrufe.append(threading.current_thread())
            return DEV

        self.hosts.side_effect = hostliste

        def lesen(**kwargs):
            leser.append(threading.current_thread())
            if len(leser) == 2:
                zweimal.set()
            return {"leitung": {"down_mbit": len(leser)}}

        def personen(*args):
            zweimal.wait(6)
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

        with patch.object(F, "lies_netz", side_effect=lesen), patch.object(F, "ein_zyklus", side_effect=personen), \
                self.assertRaises(SystemExit) as ende:
            F.main()
        self.assertEqual(ende.exception.code, 0)
        self.assertEqual(len(leser), 2)
        self.assertIs(leser[0], leser[1])
        self.assertTrue(leser[0].daemon)
        self.assertFalse(leser[0].is_alive())
        self.assertEqual(len(abrufe), 1)
        self.assertNotIn(abrufe[0], [leser[0], threading.main_thread()])
        self.assertFalse(abrufe[0].is_alive())
        self.assertGreaterEqual(self.cl.publish.call_count, 2)
        self.cl.disconnect.assert_called_once()
        self.cl.loop_stop.assert_called_once()
