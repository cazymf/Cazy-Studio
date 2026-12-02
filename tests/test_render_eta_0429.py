import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'source'))
import engine

class EstimateTests(unittest.TestCase):
    def test_constant_rate(self):
        meter=engine.ExportTimeEstimate(0)
        self.assertEqual(meter.read(3),(3,None,None))
        for t in range(1,11):meter.observe(t,t*2)
        elapsed,eta,rate=meter.read(10)
        self.assertEqual(elapsed,10)
        self.assertAlmostEqual(eta,40)
        self.assertAlmostEqual(rate,120)
        meter.observe(11,19)
        self.assertEqual(meter.progress,20)
        self.assertIsNone(meter.read(26)[1])
        meter.observe(30,100)
        self.assertEqual(meter.read(30),(30,0,None))

    def test_speed_changes(self):
        meter=engine.ExportTimeEstimate(0)
        for t in range(1,61):meter.observe(t,t*.5)
        before=meter.read(60)[1]
        for t in range(61,81):meter.observe(t,30+(t-60)*2)
        self.assertLess(meter.read(80)[1],before)
        self.assertEqual(engine.export_clock(3661),'1:01:01')
        self.assertEqual(engine.export_clock(65),'01:05')

if __name__=='__main__':unittest.main()
