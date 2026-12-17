import copy
import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('vector_measure', ROOT / 'tools' /
                                             'measure_research_vectorization.py')
measure = importlib.util.module_from_spec(spec)
spec.loader.exec_module(measure)


class VectorMeasurementTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec('numpy'), 'optional NumPy unavailable')
    def test_visibility_exact_boundary_and_both_operators(self):
        import numpy as np

        doc = json.loads((ROOT / 'examples' / 'research_data' /
                          'synthetic-backtest.json').read_text(encoding='utf-8'))
        doc = copy.deepcopy(doc)
        doc['cases'][0]['bars'][0]['available_at'] = None
        doc['cases'][1]['bars'][0]['available_at'] = '2026-01-02T02:00:00.000001Z'
        values, excluded = measure.signals(doc, '2026-01-02T02:00:00Z', 'TWD_per_share')
        self.assertEqual((len(values), excluded), (2, 2))
        limits = [measure.fixed('104.99999999'), measure.fixed('105'),
                  measure.fixed('105.00000001')]
        self.assertEqual(measure.scalar(values, limits, 'gte'),
                         [[True, True, False], [True, True, False]])
        for op in ('gte', 'lte'):
            self.assertEqual(measure.scalar(values, limits, op),
                             measure.vector(values, limits, op, np))
        with self.assertRaises(ValueError):
            measure.fixed('1.000000001')
        with self.assertRaises(ValueError):
            measure.signals(doc, '2026-01-02T02:00:00Z', 'USD')

    def test_stateful_mode_rejected(self):
        result = subprocess.run([sys.executable, str(ROOT / 'tools' /
                                 'measure_research_vectorization.py'), '--input',
                                 str(ROOT / 'examples' / 'research_data' /
                                     'synthetic-backtest.json'), '--as-of',
                                 '2026-01-05T06:00:00Z', '--unit', 'TWD_per_share',
                                 '--mode', 'fills'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('invalid choice', result.stderr)


if __name__ == '__main__':
    unittest.main()
