"""Mitschnitt ohne echte Box, Zugangsdaten, MQTT oder Wartezeiten von Minuten."""
import io
import signal
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from verkehr_daten import PC, kopf, rahmen, satz, testnetz
import fritzgps as F


IP = "192.0.2.1"
CFG = {"aktiv": True, "schnittstelle": "1-lan", "snaplen": 96, "cpu_max": 85}
DEV = {"active": [{"name": "PC", "mac": PC.hex(":")}]}
LAST = {"cpuutil": {"series": [[20, "90"]]}}


class Live:
    """Liefert sofort einen Datensatz und danach kleine Bloecke bis zum Stopp."""
    def __init__(self):
        self.gelesen = threading.Event()
        self.closed = False

    def read1(self, n):
        if not self.gelesen.is_set():
            self.gelesen.set()
            return kopf() + satz(rahmen())
        time.sleep(0.005)
        return satz(rahmen())

    def read(self, n):
        raise AssertionError("read wartet auf einen vollen Block")

    def close(self):
        self.closed = True


class MitschnittTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(testnetz())
        self.enterContext(patch.dict(F.C, {"master_ip": IP, "netz_mitschnitt": CFG,
                                            "netz_geraete": [{"id": "pc", "namen": ["PC"]}]}, clear=True))
        self.enterContext(patch.dict(F._sids, {}, clear=True))
        self.enterContext(patch.object(F, "_mitschnitt", [None]))
        # Hier zaehlt der Ablauf, den TR-064-Weg prueft test_online_monitor.py
        self.enterContext(patch.object(F, "_online_monitor", side_effect=lambda ip: F._data_lua(ip, "netMoni")))
        self.login = self.enterContext(patch.object(F, "login", return_value="alt"))
        self.http = self.enterContext(patch.object(F.urllib.request, "urlopen", side_effect=self.box))
        self.log = self.enterContext(patch("builtins.print"))
        self.m = F.Mitschnitt(CFG)
        self.stream = Live()
        self.stopp = threading.Event()
        self.aufrufe = []
        self.addCleanup(self.aufraeumen)

    def aufraeumen(self):
        if self.m._thread and self.m._thread.is_alive():
            self.m.stoppen()

    def box(self, req, timeout):
        ziel = urlsplit(req if isinstance(req, str) else req.full_url)
        self.assertEqual((ziel.hostname, ziel.path), (IP, "/cgi-bin/capture_notimeout"))
        q = parse_qs(ziel.query)
        self.assertEqual(q["ifaceorminor"], ["1-lan"])
        self.assertLessEqual(timeout, 3)
        self.aufrufe.append((q["capture"][0], q["sid"][0]))
        if q["capture"] == ["Start"]:
            self.assertEqual(q["snaplen"], ["96"])
            if isinstance(self.stream, Exception):
                raise self.stream
            return self.stream
        self.stopp.set()
        return io.BytesIO(b"OK")

    def test_sigterm_und_mehrfacher_stopp(self):
        mqtt = Mock()
        # Hauptschleife durch den Aufruf des tatsaechlich registrierten Handlers ersetzen.
        def signal_senden(*args):
            self.m.start()
            self.assertTrue(self.stream.gelesen.wait(2))
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        self.enterContext(patch.dict(sys.modules, {"paho": mqtt, "paho.mqtt": mqtt.mqtt,
                                                  "paho.mqtt.client": mqtt.mqtt.client}))
        self.enterContext(patch("builtins.open", side_effect=FileNotFoundError))
        self.enterContext(patch.object(F, "Mitschnitt", return_value=self.m))
        self.enterContext(patch.object(F, "_dienst", side_effect=signal_senden))
        F.C.update(personen=[], abwesend_nach_s=60, mqtt={"host": IP, "user": None, "passwort": None})
        with self.assertRaises(SystemExit) as ende:
            F.main()
        self.assertEqual(ende.exception.code, 0)
        self.m.stoppen()
        self.assertEqual(self.aufrufe, [("Start", "alt"), ("Stop", "alt")])
        self.assertTrue(self.stream.closed)
        self.assertFalse(self.m._thread.is_alive())
        self.assertIsNone(self.m.verkehr())

    def test_cpu_pause_trotz_monitorfehler_und_ende_im_warten(self):
        F._mitschnitt[0] = self.m
        self.m.start()
        self.assertTrue(self.stream.gelesen.wait(2))
        with patch.object(F, "_data_lua", side_effect=[LAST, ValueError(), LAST, OSError()]):
            F.lies_netz()
            self.assertFalse(self.stopp.is_set())
            F.lies_netz()
        self.assertTrue(self.stopp.wait(2))
        self.assertIsNone(self.m.verkehr())
        self.assertTrue(1795 <= self.m.pause_bis - time.monotonic() <= 1800)
        self.m.stoppen()
        self.assertFalse(self.m._thread.is_alive())
        self.assertEqual(self.aufrufe, [("Start", "alt"), ("Stop", "alt")])

    def test_cpu_folge_und_pause_ohne_verlaengerung(self):
        uhr = Mock(return_value=100)
        with patch.object(F, "time", SimpleNamespace(monotonic=uhr)), \
                patch.object(F, "_data_lua", side_effect=[LAST, OSError(), LAST, LAST, LAST]) as api:
            for _ in range(3):
                self.m.cpu_pruefen()
            self.assertEqual(self.m.pause_bis, 0)
            self.m.cpu_pruefen()
            self.assertEqual(self.m.pause_bis, 1900)
            uhr.return_value = 1899
            self.m.cpu_pruefen()
            self.assertEqual(api.call_count, 4)
            uhr.return_value = 1900
            self.m.cpu_pruefen()
            self.assertTrue(self.m._aktiv())
            self.assertEqual(self.m.hoch, 1)

    def test_pause_im_login_verhindert_start(self):
        def pause(*args, **kwargs):
            self.m.pause_bis = time.monotonic() + 1800
            return "alt"

        self.login.side_effect = pause
        self.m._stream()
        self.http.assert_not_called()

    def test_streamfehler_und_eof_stoppen_vor_neuanmeldung(self):
        for antwort in (b"<html>login</html>".ljust(30), kopf() + satz(rahmen()), TimeoutError(),
                        HTTPError("", 403, "", {}, io.BytesIO())):
            with self.subTest(fall=type(antwort).__name__):
                self.aufrufe.clear()
                F._sids.clear()
                self.login.side_effect = ["alt", "neu"]
                self.stream = io.BytesIO(antwort) if isinstance(antwort, bytes) else antwort
                with self.assertRaises((ValueError, EOFError, OSError)):
                    self.m._stream()
                self.assertIsNone(self.m.verkehr())
                self.assertEqual(self.aufrufe, [("Start", "alt"), ("Stop", "alt")])
                self.assertEqual(F.get_sid(IP), "neu")
                if isinstance(antwort, bytes):
                    self.assertTrue(self.stream.closed)

    def test_erneuter_stopp_mit_frischer_sid(self):
        self.login.side_effect = ["alt", "neu"]
        self.stream = io.BytesIO(b"")
        def abgelaufen(req, timeout):
            antwort = self.box(req, timeout)
            if self.aufrufe[-1] == ("Stop", "alt"):
                return io.BytesIO(b"<html>Login</html>")
            return antwort

        self.http.side_effect = abgelaufen
        with self.assertRaises(EOFError):
            self.m._stream()
        self.assertEqual(self.aufrufe, [("Start", "alt"), ("Stop", "alt"), ("Stop", "neu")])
        self.assertIsNone(self.m._stop_offen)
        F._sid_verwerfen(IP, "alt")
        self.assertEqual(F.get_sid(IP), "neu")

    def test_unbestaetigter_stopp_kein_zweiter_start(self):
        self.stream = io.BytesIO(b"")
        def ausfall(req, timeout):
            antwort = self.box(req, timeout)
            if isinstance(req, str):
                raise TimeoutError()
            return antwort

        self.http.side_effect = ausfall
        with self.assertRaises(RuntimeError):
            self.m._stream()
        self.assertEqual(len(self.aufrufe), 3)
        with patch.object(self.m.halt, "wait", side_effect=lambda sek: self.m.halt.set()) as warten:
            self.m._schleife()
        warten.assert_called_once_with(30)
        self.assertEqual([a for a, _ in self.aufrufe], ["Start"] + ["Stop"] * 4)
        with self.assertRaisesRegex(RuntimeError, "unbestaetigt"):
            self.m.stoppen()

    def test_wiederverbindung_mit_wartezeit_und_frischer_sid(self):
        self.login.side_effect = [None, "alt", "neu"]
        self.stream = io.BytesIO(b"")
        wartezeiten = []
        def warten(sek):
            wartezeiten.append(sek)
            if len(wartezeiten) == 2:
                self.stream = io.BytesIO(b"")
            if len(wartezeiten) == 3:
                self.m.halt.set()

        with patch.object(self.m.halt, "wait", side_effect=warten):
            self.m._schleife()
        self.assertEqual(wartezeiten, [30, 30, 30])
        self.assertEqual(self.aufrufe, [("Start", "alt"), ("Stop", "alt"),
                                       ("Start", "neu"), ("Stop", "neu")])

    def test_abgelaufene_sid_data_lua(self):
        self.login.side_effect = ["alt", "neu"]
        with patch.object(F, "http", side_effect=[b"<html>Login</html>", b'{"data":{}}']):
            with self.assertRaises(ValueError):
                F._data_lua(IP, "ecoStat")
            self.assertEqual(F._data_lua(IP, "ecoStat"), {})
        self.assertEqual(self.login.call_count, 2)

    def test_ueberlast_ueberspringt_ganze_saetze_und_sperrt_feed(self):
        self.m.macs(DEV)
        r = satz(rahmen())
        # Trotz Schnitt mitten im dritten Paket muss der vierte Satz lesbar sein.
        stream = io.BytesIO(kopf() + r + r[:10])
        teile = iter([stream.read(), r[10:] + r + r[:4], r[4:], b""])
        quelle = SimpleNamespace(read=lambda n: next(teile))
        uhr = Mock(side_effect=[0, 0, 0, 0.5, 0.5, 0.501, 0.501, 0.8, 0.801])
        cpu = Mock(side_effect=[0, 0.5, 0.5, 0.501, 0.501, 0.502])
        with patch.object(F, "time", SimpleNamespace(monotonic=uhr, thread_time=cpu, time=lambda: 100)), \
                patch.object(self.m, "_aktiv", return_value=True), self.assertRaises(EOFError):
            self.m._lesen(quelle)
        self.assertEqual((self.m.ausgelassen, self.m.z.pakete), (2, 2))
        with patch.object(F, "time", SimpleNamespace(monotonic=lambda: 1)):
            self.assertIsNone(self.m.verkehr())

    def test_wartezeit_anderer_threads_verbraucht_kein_cpu_budget(self):
        teile = iter([kopf() + satz(rahmen()), satz(rahmen()), b""])
        quelle = SimpleNamespace(read=lambda n: next(teile))
        uhr = Mock(side_effect=[0, 0, 0, 0.5, 0.5, 0.501])
        cpu = Mock(side_effect=[0, 0.001, 0.001, 0.002])
        with patch.object(F, "time", SimpleNamespace(monotonic=uhr, thread_time=cpu, time=lambda: 100)), \
                patch.object(self.m, "_aktiv", return_value=True), self.assertRaises(EOFError):
            self.m._lesen(quelle)
        self.assertEqual((self.m.ausgelassen, self.m.z.pakete), (0, 2))

    def test_lies_netz_bis_zum_board(self):
        import praesenz_lesen as board
        F._mitschnitt[0] = self.m
        self.m.macs(DEV)
        self.m.z.paket(101, rahmen(), 625000)
        self.m.letztes_paket = time.monotonic()
        self.m._bereit_ab = 0
        with patch.object(F, "_data_lua", side_effect=[LAST, {}, DEV]), \
                patch.object(F.NZ.time, "time", return_value=106):
            feed = F.lies_netz()
        sensor = {"state": "1", "last_reported": board._iso(106), "attributes": feed}
        g = board._netz(sensor, 106)["geraete"][0]
        self.assertEqual((g["down_mbit"], g["up_mbit"], g["spitze_mbit"], g["verlauf_mbit"]),
                         (1, 0, 1, [1]))

    def test_stopp_hat_vorrang_vor_pause(self):
        self.m.pause_bis = time.monotonic() + 1800
        self.m._stop_offen = "alt"
        with patch.object(self.m.halt, "wait", side_effect=lambda sek: self.m.halt.set()) as warten:
            self.m._schleife()
        self.assertGreater(warten.call_args.args[0], 1700)
        self.assertEqual(self.aufrufe, [("Stop", "alt")])
        self.assertIsNone(self.m._stop_offen)

    def test_neue_mac_oder_gastwechsel_verwirft_alte_werte(self):
        self.m._bereit_ab = 0
        self.m.letztes_paket = time.monotonic()
        self.m.macs(DEV)
        self.assertIsNone(self.m.verkehr())  # vorher noch keine Zuordnung
        self.m.letztes_paket = time.monotonic()
        self.m._bereit_ab = 0
        self.m.macs(DEV)
        self.assertIsNotNone(self.m.verkehr())
        self.m.macs({"active": [dict(DEV["active"][0], guest=True)]})
        self.assertIsNone(self.m.verkehr())
