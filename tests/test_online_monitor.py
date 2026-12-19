"""Online-Monitor ueber TR-064 (FRITZ!OS 8.51 ohne netMoni). Nur simulierte Antworten."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lisa"))
import fritzgps as F

IP = "192.0.2.5"


def soap(**felder):
    return ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
            '<u:R xmlns:u="urn:x">' + "".join(f"<{k}>{v}</{k}>" for k, v in felder.items()) + "</u:R></s:Body></s:Envelope>")


class OnlineMonitor(unittest.TestCase):
    def setUp(self):
        self.monitor = dict(Newmax_ds=125000000, Newmax_us=62500000, Newds_current_bps="250000,125000",
                            Newmc_current_bps="125000,0", Newus_current_bps="125000,0")
        self.standard, self.status, self.aufrufe = "1.WANPPPConnection.1", {"ppp": "Connected", "ip": "Connecting"}, []
        self.enterContext(patch.dict(F.C, {"master_ip": IP, "netz_geraete": []}, clear=True))
        self.enterContext(patch.object(F, "_mitschnitt", [None]))
        self.enterContext(patch("builtins.print"))
        self.enterContext(patch.object(F, "tr064", self.tr064))
        self.lua = self.enterContext(patch.object(F, "_data_lua"))

    def tr064(self, ip, svc, ctrl, aktion, inner, timeout=12):
        self.aufrufe.append(aktion)
        if aktion == "X_AVM-DE_GetOnlineMonitor":
            return soap(**self.monitor)
        if aktion == "GetDefaultConnectionService":
            return soap(NewDefaultConnectionService=self.standard)
        return soap(NewConnectionStatus=self.status["ppp" if "PPP" in svc else "ip"])

    def test_werte_bis_zum_feed_ohne_data_lua(self):
        leitung = F.lies_netz(geraete_lesen=lambda ip: None)["leitung"]
        self.assertEqual(leitung, {
            "online": True, "down_mbit": 3.0, "up_mbit": 1.0, "down_max_mbit": 1000, "up_max_mbit": 500,
            "down_pct": 0.3, "up_pct": 0.2, "gast_down_mbit": None,
            "verlauf_down_mbit": [1.0, 3.0], "verlauf_up_mbit": [0.0, 1.0], "takt_s": 5})
        self.lua.assert_not_called()

    def test_verbindung_des_standarddienstes(self):
        self.assertTrue(F.lies_netz(geraete_lesen=lambda ip: None)["leitung"]["online"])
        self.status["ppp"] = "Disconnected"
        self.assertFalse(F.lies_netz(geraete_lesen=lambda ip: None)["leitung"]["online"])
        self.standard, self.status["ip"] = "1.WANIPConnection.1", "Connected"
        self.assertTrue(F.lies_netz(geraete_lesen=lambda ip: None)["leitung"]["online"])

    def test_ohne_messwerte_kein_leerer_feed(self):
        self.monitor["Newds_current_bps"] = ""
        self.assertIsNone(F.lies_netz(geraete_lesen=lambda ip: None))


if __name__ == "__main__":
    unittest.main()
