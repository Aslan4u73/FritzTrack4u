"""Regression zum Live-Befund vom 13.12.2026. Nur lokale, simulierte Antworten."""
import io
import json
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lisa"))
import fritzgps as F


IP = "192.0.2.77"
MAC = "02:00:00:00:00:77"
DEV = (f"<List><Item><MACAddress>{MAC}</MACAddress><HostName>PC</HostName>"
       "<Active>1</Active><X_AVM-DE_Guest>0</X_AVM-DE_Guest></Item></List>").encode()
HOST_URL = "http://" + IP + ":49000/devicehostlist.lua"


class LiveBefund(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        cfg = {"master_ip": IP, "netz_takt_s": 5, "netz_geraete": [{"id": "pc", "namen": ["PC"]}],
               "fritzbox": {"user": "test", "passwort": "test"}}
        stack.enter_context(patch.dict(F.C, cfg, clear=True))
        for name in ("_sids", "_netdev_cache", "_namecache"):
            stack.enter_context(patch.object(F, name, {}))
        stack.enter_context(patch.object(F, "_namecache_ts", [None]))
        stack.enter_context(patch.object(F, "_mitschnitt", [None]))
        # Takt-Tests brauchen nur eine Box-Antwort, den TR-064-Weg prueft test_online_monitor.py
        stack.enter_context(patch.object(F, "_online_monitor", side_effect=lambda ip: F._data_lua(ip, "netMoni")))
        stack.enter_context(patch("builtins.print"))
        self.login_original = F.login
        self.login = stack.enter_context(patch.object(F, "login", return_value="sid"))
        self.box = stack.enter_context(patch.object(F.urllib.request, "urlopen"))
        self.tr = stack.enter_context(patch.object(F, "tr064", return_value=(
            "<Response><NewX_AVM-DE_HostListPath>/devicehostlist.lua</NewX_AVM-DE_HostListPath></Response>")))
        self.sekunde = 0
        stack.enter_context(patch.object(F.P, "time", SimpleNamespace(time=lambda: 100000 + self.sekunde)))
        stack.enter_context(patch.object(F, "time", SimpleNamespace(monotonic=lambda: self.sekunde)))

    def test_netdev_15_s_netmoni_2_s(self):
        # Die Uhr springt nur im Netz-Thread. Der Hauptzyklus steckt bis t=15
        # in urlopen. Bei einer gemeinsamen HTTP-Sperre scheitert die Barriere.
        start, fertig, freigabe = threading.Event(), threading.Event(), threading.Event()
        halt = threading.Event()
        cl = Mock()
        cl.publish.return_value.rc = 0
        aufrufe, dateien = [], []
        m = F._mitschnitt[0] = F.Mitschnitt({"cpu_max": 85})

        def box(req, timeout):
            page = "Hosts" if req.full_url == HOST_URL else parse_qs(req.data.decode())["page"][0]
            aufrufe.append((self.sekunde, page, timeout, threading.current_thread()))
            if page == "Hosts":
                start.set()
                if not fertig.wait(2):
                    raise TimeoutError()
                return io.BytesIO(DEV)
            elif page == "netMoni":
                self.sekunde += 2
                data = {"sync_groups": [{"ds_bps_curr": [125000 * self.sekunde]}]}
            elif page == "ecoStat":
                data = {"cpuutil": {"series": [30]}}
            else:
                raise ValueError(page)
            return io.BytesIO(json.dumps({"data": data}).encode())

        def warten(dauer):
            if pfad.exists():
                dateien.append((self.sekunde, json.loads(pfad.read_text(encoding="utf-8"))))
            self.sekunde += dauer
            if self.sekunde >= 15 and not fertig.is_set():
                fertig.set()
                if not freigabe.wait(2):
                    halt.set()
            if self.sekunde > 70 or len(dateien) > 20:
                halt.set()

        def netz():
            self.assertTrue(start.wait(2))
            F._netz_schleife(cl, halt)

        self.box.side_effect = box
        with tempfile.TemporaryDirectory(dir=ROOT) as ordner:
            pfad = Path(ordner) / "netz.json"
            with patch.object(F, "NETZ_JSON", str(pfad)), patch.object(halt, "wait", warten), \
                    ThreadPoolExecutor(max_workers=1) as pool:
                lauf = pool.submit(netz)
                try:
                    self.assertTrue(F.refresh_namecache())
                    self.assertEqual(self.sekunde, 15)
                finally:
                    freigabe.set()
                lauf.result(timeout=3)
            self.assertEqual(list(pfad.parent.iterdir()), [pfad])

        self.tr.assert_called_once()
        self.assertNotIn("netDev", [p for _, p, _, _ in aufrufe])
        self.assertEqual([(t, timeout, th) for t, p, timeout, th in aufrufe if p == "Hosts"],
                         [(0, 20, threading.main_thread())])
        self.assertEqual([(t, timeout) for t, p, timeout, _ in aufrufe if p == "netMoni"],
                         [(t, 8) for t in range(0, 71, 5)])
        cpu = [t for t, p, timeout, _ in aufrufe if p == "ecoStat" and timeout == 8]
        self.assertEqual(len(cpu), 2)
        self.assertGreaterEqual(cpu[1] - cpu[0], 60)
        self.assertEqual([t for t, _ in dateien], list(range(2, 73, 5)))
        for t, feed in dateien:
            self.assertEqual(feed["stand"], F.P.iso(100000 + t))
            self.assertEqual(feed["leitung"]["down_mbit"], t)
            self.assertEqual(feed["geraete"][0]["online"], t >= 15)
            self.assertEqual(feed["geraete"][0]["bekannt"], t >= 15)
            if t < 15:
                self.assertFalse(feed["verkehr_je_geraet"])
        self.assertEqual(m.z.macs, {bytes.fromhex(MAC.replace(":", "")): "pc"})
        self.login.assert_called_once()

    def test_letzter_stand_bleibt_bei_timeout_und_defekter_liste(self):
        self.box.side_effect = [io.BytesIO(DEV), TimeoutError(), io.BytesIO(b'{"data":{}}'),
                                io.BytesIO(b"<List><Item/></List>"), io.BytesIO(b'{"data":{}}')]
        self.assertTrue(F.refresh_namecache())
        self.login.assert_not_called()
        with ThreadPoolExecutor(max_workers=1) as pool:
            for self.sekunde in (120, 240):
                self.assertFalse(F.refresh_namecache())
                with patch.object(F, "_data_lua", wraps=F._data_lua) as lua:
                    feed = pool.submit(F.lies_netz).result(timeout=2)
                self.assertEqual([c.args[1] for c in lua.call_args_list], ["netMoni"])
                self.assertTrue(feed["geraete"][0]["online"])
        self.assertEqual(self.tr.call_count, 3)
        self.login.assert_called_once()

    def test_langsamer_login_und_taktueberziehung(self):
        self.login.side_effect = self.login_original
        halt = threading.Event()
        cl = Mock()
        cl.publish.return_value.rc = 0
        starts, enden = [], []

        def box(req, timeout):
            if req.full_url.endswith("/login_sid.lua"):
                self.assertGreaterEqual(timeout, 12)
                self.sekunde += 12
                return io.BytesIO(b"<Challenge>test</Challenge>")
            if "/login_sid.lua?" in req.full_url:
                return io.BytesIO(b"<SID>1234567890123456</SID>")
            self.assertEqual(parse_qs(req.data.decode())["page"], ["netMoni"])
            starts.append((self.sekunde, threading.current_thread()))
            self.sekunde += 7
            enden.append(self.sekunde)
            return io.BytesIO(b'{"data":{}}')

        def warten(dauer):
            self.sekunde += dauer
            if len(enden) >= 3 or self.sekunde > 45:
                halt.set()

        self.box.side_effect = box
        with patch.object(halt, "wait", warten), patch.object(F, "schreibe_json_atomar"), \
                ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(F._netz_schleife, cl, halt).result(timeout=2)
        self.login.assert_called_once()
        self.assertEqual(len(starts), 3)
        self.assertEqual(len({th for _, th in starts}), 1)
        self.assertEqual(starts[0][0], 12)
        for (start, _), ende in zip(starts[1:], enden):
            self.assertGreaterEqual(start, ende)

    def test_sid_bleibt_bei_transport_und_datenfehlern(self):
        self.box.side_effect = [TimeoutError(), TimeoutError(), HTTPError("", 500, "", {}, io.BytesIO()),
                                io.BytesIO(b""), io.BytesIO(b'{"data":'), io.BytesIO(b'{"data":{}}')]
        for page in ("netMoni", "ecoStat", "netDev", "netMoni", "netMoni"):
            with self.assertRaises((OSError, ValueError)):
                F._data_lua(IP, page)
        self.assertEqual(F._data_lua(IP, "netMoni"), {})
        self.login.assert_called_once()

    def test_neuanmeldung_nach_403_und_loginseite(self):
        self.login.side_effect = ["eins", "zwei", "drei"]
        self.box.side_effect = [HTTPError("", 403, "", {}, io.BytesIO()),
                                io.BytesIO(b"<html>Login</html>"), io.BytesIO(b'{"data":{}}')]
        with self.assertRaises(HTTPError):
            F._data_lua(IP, "netMoni")
        with self.assertRaises(ValueError):
            F._data_lua(IP, "netMoni")
        self.assertEqual(F._data_lua(IP, "netMoni"), {})
        self.assertEqual([parse_qs(c.args[0].data.decode())["sid"][0] for c in self.box.call_args_list],
                         ["eins", "zwei", "drei"])
