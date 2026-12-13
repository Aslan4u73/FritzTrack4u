"""Kompatibilitaet fuer unittest discover unter Python 3.9 und 3.10."""
import unittest


if not hasattr(unittest.TestCase, "enterContext"):
    def enterContext(self, cm):
        result = type(cm).__enter__(cm)
        self.addCleanup(type(cm).__exit__, cm, None, None, None)
        return result

    unittest.TestCase.enterContext = enterContext
