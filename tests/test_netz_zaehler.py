"""Tests fuer lisa/netz_zaehler.py - nur Platzhalter-Adressen."""
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lisa"))
import netz_zaehler as NZ  # noqa: E402

BOX = bytes.fromhex("020000000001")
KONSOLE = bytes.fromhex("020000000009")
TV = bytes.fromhex("02000000000a")
MACS = {"02:00:00:00:00:09": "konsole", "02-00-00-00-00-0A": "tv"}


def eth4(dst, src, sip, dip):
    ip = bytes([0x45, 0, 0, 0] + [0] * 8) + bytes(sip) + bytes(dip)
    return dst + src + b"\x08\x00" + ip


def eth6(dst, src, sip, dip):
    import ipaddress
    ip = bytes(8) + ipaddress.IPv6Address(sip).packed + ipaddress.IPv6Address(dip).packed
    return dst + src + b"\x86\xdd" + ip


LAN_K, LAN_T, NETZ = [192, 168, 1, 9], [192, 168, 1, 10], [93, 184, 216, 34]


class Zaehlen(unittest.TestCase):
    def test_download_upload_und_lan_intern(self):
        z = NZ.Zaehler(MACS)
        z.paket(100.0, eth4(KONSOLE, BOX, NETZ, LAN_K), 1_250_000)   # Download
        z.paket(101.0, eth4(BOX, KONSOLE, LAN_K, NETZ), 625_000)     # Upload
        z.paket(102.0, eth4(TV, KONSOLE, LAN_K, LAN_T), 9_999_999)   # LAN-intern: zaehlt nicht
        s = z.stand(jetzt=106.0)
        self.assertEqual((s["konsole"]["down_mbit"], s["konsole"]["up_mbit"]), (2.0, 1.0))  # /5 s
        self.assertNotIn("tv", s)

    def test_ipv6_und_rest(self):
        z = NZ.Zaehler(MACS)
        z.paket(100.0, eth6(TV, BOX, "2a00:1450::1", "2001:db8:1::10"), 625_000)
        z.paket(100.0, eth6(TV, BOX, "fe80::1", "fe80::2"), 999)                    # link-local
        z.paket(100.0, eth4(BOX, bytes.fromhex("0200000000ff"), [192, 168, 1, 50], NETZ), 625_000)
        s = z.stand(jetzt=106.0)
        self.assertEqual(s["tv"]["down_mbit"], 1.0)
        self.assertEqual(s["_rest"]["up_mbit"], 1.0)

    def test_fenster_und_verlauf(self):
        z = NZ.Zaehler(MACS, anzahl=3)
        for t in (100.0, 105.0, 110.0, 115.0):
            z.paket(t, eth4(KONSOLE, BOX, NETZ, LAN_K), 625_000)
        s = z.stand(jetzt=121.0)["konsole"]
        self.assertEqual(s["verlauf_mbit"], [1.0, 1.0, 1.0])   # nur 3 Fenster behalten
        self.assertEqual(s["spitze_mbit"], 1.0)

    def test_vlan(self):
        z = NZ.Zaehler(MACS)
        r = eth4(KONSOLE, BOX, NETZ, LAN_K)
        r = r[:12] + b"\x81\x00\x00\x05" + r[12:]
        z.paket(100.0, r, 625_000)
        self.assertEqual(z.stand(jetzt=106.0)["konsole"]["down_mbit"], 1.0)

    def test_pcap_stream_in_stuecken(self):
        z = NZ.Zaehler(MACS)
        uhr = iter([100.0, 100.5])
        leser = NZ.PcapLeser(z, uhr=lambda: next(uhr))
        kopf = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 96, 1)
        rahmen = eth4(KONSOLE, BOX, NETZ, LAN_K)
        rec = struct.pack("<IIII", 1, 0, len(rahmen), 1500) + rahmen
        daten = kopf + rec + rec
        for i in range(0, len(daten), 7):
            leser.futter(daten[i:i + 7])
        self.assertEqual(z.gezaehlt, 2)
        self.assertEqual(z.stand(jetzt=106.0)["konsole"]["down_mbit"], 0.0)  # 3000 B / 5 s

    def test_fritzbox_kuznetzov_pcap(self):
        z = NZ.Zaehler(MACS)
        leser = NZ.PcapLeser(z, uhr=lambda: 100.0)
        kopf = struct.pack(">IHHiIII", 0xA1B2CD34, 2, 4, 0, 0, 2048, 1)
        rahmen = eth4(KONSOLE, BOX, NETZ, LAN_K)
        rec = struct.pack(">IIII", 1, 0, len(rahmen), 625_000) + bytes(8) + rahmen
        leser.futter(kopf + rec + rec)
        self.assertEqual(z.stand(jetzt=106.0)["konsole"]["down_mbit"], 2.0)

    def test_falscher_stream(self):
        with self.assertRaises(ValueError):
            NZ.PcapLeser(NZ.Zaehler()).futter(b"\x0a\x0d\x0d\x0a" + bytes(30))
