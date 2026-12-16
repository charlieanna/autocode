import subprocess
import sys
import unittest


class TemperatureTests(unittest.TestCase):
    def invoke(self, *args):
        return subprocess.run([sys.executable, "-m", "temperature", *args], capture_output=True, text=True, timeout=10)

    def test_celsius(self):
        p = self.invoke("0", "C")
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "32.0 F\n", ""))

    def test_fahrenheit(self):
        p = self.invoke("212", "F")
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "100.0 C\n", ""))

    def test_bad_number(self):
        p = self.invoke("bad", "C")
        self.assertEqual((p.returncode, p.stdout), (2, ""))
        self.assertTrue(p.stderr)

    def test_absolute_zero_boundaries(self):
        c_min = self.invoke("-273.15", "C")
        self.assertEqual((c_min.returncode, c_min.stdout, c_min.stderr), (0, "-459.7 F\n", ""))
        f_min = self.invoke("-459.67", "F")
        self.assertEqual((f_min.returncode, f_min.stdout, f_min.stderr), (0, "-273.1 C\n", ""))
        for args in (("-273.16", "C"), ("-459.68", "F")):
            with self.subTest(args=args):
                p = self.invoke(*args)
                self.assertEqual((p.returncode, p.stdout), (2, ""))
                self.assertTrue(p.stderr)

    def test_nonfinite_rejected(self):
        for token in ("nan", "inf", "-inf"):
            with self.subTest(token=token):
                p = self.invoke(token, "C")
                self.assertEqual((p.returncode, p.stdout), (2, ""))
                self.assertTrue(p.stderr)
