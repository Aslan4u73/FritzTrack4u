"""Regressionen fuer Zaehler und die LAN-Bruecke, ausschliesslich Testnetze."""
import struct
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from verkehr_daten import BOX, PC, TV, GAST, MACS, LAN, LAN6, FERN, FERN6, NZ
from verkehr_daten import kopf, rahmen, satz, testnetz


class Verkehr(unittest.TestCase):
    def setUp(self):
        self.enterContext(testnetz())
        self.z = NZ.Zaehler(MACS)
        self.leser = NZ.PcapLeser(self.z, uhr=None)

    def test_intern_v6_auch_unbekannt_und_zwei_bekannte(self):
        for frame in (rahmen(BOX, PC, LAN6, "2001:db8:1::9"),
                      rahmen(PC, GAST, "2001:db8:1::a", LAN6),
                      rahmen(TV, PC, LAN6, FERN6), rahmen(PC, TV, FERN, LAN)):
            self.z.paket(100, frame, 625000)
        self.assertEqual(self.z.stand(105), {})

    def test_gruppenadresse_auf_ethernet_und_ip(self):
        frame = rahmen(BOX, PC, LAN, FERN)
        # Gruppenbit, alle Zielbits, IPv4- und IPv6-Multicast, Broadcast.
        for ziel in (bytes([BOX[0] | 1]) + BOX[1:], bytes([255]) * 6):
            self.z.paket(100, ziel + frame[6:], 625000)
        for offset, wert, paket in ((26, 224, frame), (30, 255, frame),
                                     (22, 255, rahmen(BOX, PC, LAN6, FERN6))):
            self.z.paket(100, paket[:offset] + bytes([wert]) + paket[offset+1:], 625000)
        self.leser.futter(kopf() + satz(frame, typ=1) + satz(frame, typ=2))
        self.assertEqual(self.z.gezaehlt, 0)

    def test_doppel_vlan_und_gast(self):
        tags = b"\x88\xa8\x00\x17\x81\x00\x00\x05"
        self.z.paket(100, rahmen(BOX, PC, LAN6, FERN6, tags), 625000)
        self.z.paket(100, rahmen(PC, BOX, FERN6, LAN6, tags), 1250000)
        self.z.paket(100, rahmen(BOX, GAST, LAN, FERN, tags), 625000)
        self.z.paket(100, rahmen(GAST, BOX, FERN, LAN, tags), 625000)
        self.z.paket(100, rahmen(tags=tags)[:21], 625000)  # abgeschnittenes zweites Tag
        s = self.z.stand(105)
        self.assertEqual((s['pc']['down_mbit'], s['pc']['up_mbit'], s['pc']['spitze_mbit']), (2, 1, 3))
        self.assertEqual((s['_rest']['down_mbit'], s['_rest']['up_mbit']), (1, 1))

    def test_brueckenpaar_und_echte_wiederholungen(self):
        tagged = rahmen(tags=b"\x81\x00\x00\x05")
        frame = rahmen()
        stream = (kopf() + satz(tagged, 0, 1, 0, 1504) + satz(frame, 20, 2, 4)
                  + satz(frame, 25, 2, 4) + satz(frame, 25, 2, 4)  # kein zweites Gegenstueck
                  + satz(frame, 3000, 1, 0) + satz(frame, 3000, 2, 0))
        for i in range(0, len(stream), 7):
            self.leser.futter(stream[i:i+7])
        self.assertEqual((self.leser.dubletten, self.z.gezaehlt), (2, 4))
        self.assertEqual(self.leser.puffer, b'')

    def test_verschiedene_vlans_und_begrenzter_speicher(self):
        block = kopf("<") + b"".join(
            satz(rahmen(tags=struct.pack("!HH", 0x8100, i)) + struct.pack("!I", i // 2),
                 i, 1, (i % 2)*4, endian="<") for i in range(1400))
        self.assertEqual(self.leser.futter(block), 1400)
        self.assertEqual(self.z.gezaehlt, 1400)
        self.assertLessEqual(len(self.leser._bruecke), 512)

    def test_defekter_satzkopf(self):
        for incl, orig in ((97, 1500), (96, 95), (0, 1500)):
            with self.subTest(incl=incl, orig=orig), self.assertRaises(ValueError):
                NZ.PcapLeser(self.z).futter(kopf() + struct.pack(">IIII", 1, 0, incl, orig) + bytes(8))

    def test_stand_vor_verspaetetem_paket(self):
        self.z.paket(101, rahmen(), 625000)
        vorher = self.z.stand(105)
        self.z.paket(104.99, rahmen(), 625000)
        self.assertEqual(vorher['pc']['verlauf_mbit'], [1])
        self.assertEqual(self.z.stand(110)['pc']['verlauf_mbit'], [2, 0])
        self.assertEqual(self.z.stand(10**9), {})
        self.z.paket(101, rahmen(), 625000)
        self.assertEqual(self.z.stand(10**9 + 5), {})

    def test_parallel_wechsel_und_stand(self):
        start = Barrier(4, timeout=3)
        frame = rahmen()
        self.z.paket(100, frame, 625000)

        def schreiben():
            start.wait()
            for _ in range(2000):
                self.z.paket(105, frame, 625)

        def wechseln():
            start.wait()
            for _ in range(1000):
                self.z.setze_macs({})
                self.z.setze_macs(MACS)

        def lesen():
            start.wait()
            for _ in range(1000):
                self.assertEqual(self.z.stand(105)['pc']['down_mbit'], 1.0)

        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = [pool.submit(fn) for fn in (schreiben, wechseln, lesen, schreiben)]
            for job in jobs:
                job.result(timeout=5)
        self.assertEqual((self.z.pakete, self.z.gezaehlt), (4001, 4001))
        self.assertAlmostEqual(sum(v['down_mbit'] for v in self.z.stand(110).values()), 4.0, places=1)

    def test_neustart_ohne_alte_spitzen(self):
        self.z.paket(100, rahmen(), 1250000)
        self.z.neustart()
        self.z.paket(105, rahmen(), 625000)
        self.assertEqual(self.z.stand(110)['pc']['verlauf_mbit'], [1])
