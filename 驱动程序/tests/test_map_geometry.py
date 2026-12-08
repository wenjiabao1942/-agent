import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'源代码与说明'))
from map_geometry import display_geometry, wgs_to_gcj, gcj_to_wgs


class MapGeometryChecks(unittest.TestCase):
    def test_inverse_in_shanghai_and_outside_china(self):
        original=(121.4365,31.025)
        shifted=wgs_to_gcj(*original)
        self.assertGreater(abs(shifted[0]-original[0]),.001)
        restored=gcj_to_wgs(*shifted)
        self.assertAlmostEqual(restored[0],original[0],places=7)
        self.assertAlmostEqual(restored[1],original[1],places=7)
        self.assertEqual(gcj_to_wgs(0,0),(0,0))

    def test_declared_and_unknown_coordinates(self):
        line='121.4365,31.025;121.437,31.026'
        self.assertIsNone(display_geometry(line,'unverified'))
        self.assertEqual(display_geometry(line,'WGS84')['coordinates'][0],[121.4365,31.025])
        self.assertNotEqual(display_geometry(line,'GCJ-02')['coordinates'][0],[121.4365,31.025])
        for bad in ('NaN,31;121,32','181,31;121,32','121,31','x,y;121,32'):
            self.assertIsNone(display_geometry(bad,'GCJ-02'))
