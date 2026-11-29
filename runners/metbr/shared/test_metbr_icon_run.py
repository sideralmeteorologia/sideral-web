from __future__ import annotations

import datetime as dt
import unittest

from select_metbr_icon_run import source_step_map

class MetbrTomorrowMappingTests(unittest.TestCase):
    def test_day_two_target_uses_source_cycle_lead_offset(self):
        source=dt.datetime(2026,11,29,12,tzinfo=dt.timezone.utc)
        target=dt.datetime(2026,11,30,12,tzinfo=dt.timezone.utc)
        offset,steps=source_step_map(target,source,0,42)
        self.assertEqual(offset,24)
        self.assertEqual(steps,list(range(24,67,3)))

    def test_refuses_source_after_target(self):
        source=dt.datetime(2026,11,30,0,tzinfo=dt.timezone.utc)
        target=dt.datetime(2026,11,29,12,tzinfo=dt.timezone.utc)
        with self.assertRaises(ValueError): source_step_map(target,source,0,42)

    def test_refuses_non_three_hour_alignment(self):
        source=dt.datetime(2026,11,29,13,tzinfo=dt.timezone.utc)
        target=dt.datetime(2026,11,30,12,tzinfo=dt.timezone.utc)
        with self.assertRaises(ValueError): source_step_map(target,source,0,42)

if __name__ == '__main__': unittest.main()
