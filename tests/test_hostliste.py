"""TR-064-Heimnetzliste ohne Box oder lokale Konfiguration."""
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree.ElementTree import ParseError

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lisa"))
import fritzgps as F


IP = "192.0.2.9"
XML = (ROOT / "fixtures" / "hostlist_beispiel.xml").read_bytes()
SOAP = """<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">
<s:Body><u:GetHostListPathResponse xmlns:u="urn:dslforum-org:service:Hosts:1">
<NewX_AVM-DE_HostListPath>/devicehostlist.lua?a=1&amp;b=2</NewX_AVM-DE_HostListPath>
</u:GetHostListPathResponse></s:Body></s:Envelope>"""


def test_hostliste_netdev():
    dev = F._hostliste_netdev(XML)
    wlan, lan, gast = dev["active"]
    offline, = dev["passive"]
    assert wlan["name"] == "PS5-TEST01"
    assert wlan["mac"] == "02:00:00:00:00:01"
    assert wlan["state"] == {"class": "globe_online"}
    assert wlan["type"] == "wlan"
    assert "115 Mbit/s" in wlan["properties"][0]["txt"]
    assert lan["type"] == "ethernet"
    assert lan["port"] == "LAN 3 mit 1000 Mbit/s"
    assert offline["type"] == "unknown"
    assert offline["name"] == "DESKTOP-TEST"
    assert gast["state"] == {"class": "globe_online_guest"}
    assert F.P._link_mbit(gast) == 72


def test_hostliste_im_netz_feed_und_mitschnitt():
    dev = F._hostliste_netdev(XML)
    cfg = [{"id": name, "namen": [name]} for name in
           ("PS5-TEST01", "Buero-PC-Test", "DESKTOP-TEST", "PC-192-168-189-15")]
    geraete = F.P.netz_auswerten({}, dev, cfg)["geraete"]
    assert [(g["bekannt"], g["online"], g["verbindung"], g["link_mbit"]) for g in geraete] == [
        (True, True, "WLAN", 115), (True, True, "LAN", 1000),
        (True, False, None, None), (False, False, None, None)]
    assert F.P.netz_macs(dev, cfg) == {
        "02:00:00:00:00:01": "PS5-TEST01", "02:00:00:00:00:02": "Buero-PC-Test",
        "02:00:00:00:00:03": "DESKTOP-TEST"}


@pytest.fixture
def box():
    with patch.object(F, "_netdev_cache", {}), patch.object(F, "tr064", return_value=SOAP) as tr, \
            patch.object(F, "http", return_value=XML) as download, patch.object(F, "_data_lua") as lua, \
            patch.object(F, "time") as uhr:
        uhr.monotonic.return_value = 0
        yield tr, download, uhr
        lua.assert_not_called()


def test_abruf_und_ttl(box):
    tr, download, uhr = box
    alt = F._netdev(IP)
    uhr.monotonic.return_value = 9.99
    assert F._netdev(IP) is alt
    tr.assert_called_once_with(IP, "urn:dslforum-org:service:Hosts:1", "/upnp/control/hosts",
                               "X_AVM-DE_GetHostListPath", "", timeout=20)
    download.assert_called_once_with("http://" + IP + ":49000/devicehostlist.lua?a=1&b=2", timeout=20, tries=1)
    uhr.monotonic.return_value = 10
    download.return_value = XML.replace(b"PS5-TEST01", b"Umbenannt")
    assert F._netdev(IP)["active"][0]["name"] == "Umbenannt"
    assert tr.call_count == download.call_count == 2


@pytest.mark.parametrize("fehler", [
    TimeoutError(), b"<html/>", b"<List/>", XML[:-10],
    XML.replace(b"<Active>1</Active>", b"", 1),
    XML.replace(b"devicehosts :4", b"devicehosts :5"),
])
def test_fehler_behaelt_stand_und_sperrt_abruf(box, fehler):
    tr, download, uhr = box
    alt = F._netdev(IP)
    uhr.monotonic.return_value = 10
    download.side_effect = [fehler, XML]
    with pytest.raises((TimeoutError, ParseError, ValueError)):
        F._netdev(IP)
    uhr.monotonic.return_value = 19
    with pytest.raises(ValueError):
        F._netdev(IP)
    assert F._netdev_stand(IP) is alt
    assert tr.call_count == download.call_count == 2
    uhr.monotonic.return_value = 20
    assert F._netdev(IP) == alt
    assert tr.call_count == download.call_count == 3


def test_falscher_pfad_kein_download(box):
    tr, download, _ = box
    tr.return_value = SOAP.replace("/devicehostlist.lua", "http://example.invalid/")
    with pytest.raises(ValueError):
        F._netdev(IP)
    download.assert_not_called()


def test_ungueltiger_adapterwert_behaelt_stand(box):
    _, _, uhr = box
    alt = F._netdev(IP)
    uhr.monotonic.return_value = 10
    with patch.object(F, "_hostliste_netdev", return_value={"active": [{}], "passive": [None]}), \
            pytest.raises(ValueError):
        F._netdev(IP)
    assert F._netdev_stand(IP) is alt


def test_dienst_aktualisiert_ohne_personenzyklus(box):
    tr, download, uhr = box
    halt = Mock()
    halt.is_set.return_value = False

    def warten(dauer):
        assert dauer == 10
        uhr.monotonic.return_value += dauer
        halt.is_set.return_value = uhr.monotonic.return_value >= 30
        return halt.is_set.return_value

    halt.wait.side_effect = warten
    download.side_effect = [XML, TimeoutError(), XML.replace(b"PS5-TEST01", b"Neu")]
    with patch.dict(F.C, master_ip=IP):
        F._geraete_schleife(halt)
    assert tr.call_count == download.call_count == 3
    assert F._netdev_stand(IP)["active"][0]["name"] == "Neu"


def test_gleichzeitige_abrufe_teilen_download(box):
    tr, download, uhr = box
    start, fertig = threading.Event(), threading.Event()

    def langsam(*args, **kwargs):
        start.set()
        assert fertig.wait(2)
        return XML

    download.side_effect = langsam
    with ThreadPoolExecutor(max_workers=3) as pool:
        erster = pool.submit(F._netdev, IP)
        assert start.wait(2)
        uhr.monotonic.return_value = 15
        zweiter = pool.submit(F._netdev, IP)
        try:
            assert pool.submit(F._netdev_stand, IP).result(timeout=1) is None
        finally:
            fertig.set()
        assert erster.result() is zweiter.result()
    assert tr.call_count == download.call_count == 1
