#!/usr/bin/env python3
"""Unit tests for metric math and inaccessible Android/Linux system data."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from resource_monitor import (ResourceMonitor, cpu_ticks, cpu_percent, meminfo,
                              memory_metrics, disk_card, capacity_card)

class ResourcesTest(unittest.TestCase):
    def test_cpu(self):
        with patch('resource_monitor.read_text', return_value='cpu  20 0 10 60 10 0 0 0 8 0\n'):
            self.assertEqual(cpu_ticks(), (100,70))
        self.assertEqual(cpu_percent((100,70),(200,120)), 50)
        self.assertIsNone(cpu_percent((100,70),(100,70)))
        self.assertIsNone(cpu_percent((100,70),(120,60)))
        self.assertIsNone(cpu_percent(None,(200,100)))
    def test_memory(self):
        fields=meminfo('MemTotal: 1000 kB\nMemAvailable: 250 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\nBad: no kB\n')
        total,avail,source=memory_metrics(fields)
        self.assertEqual((total,avail,source),(1024000,256000,'MemAvailable'))
        self.assertEqual(capacity_card('ram','RAM',total,avail)['percent'],75)
        self.assertEqual(capacity_card('swap','Swap',0,0)['value'],'Not configured')
        fields=meminfo('MemTotal: 1000 kB\nMemFree: 100 kB\nBuffers: 10 kB\nCached: 100 kB\nSReclaimable: 20 kB\nShmem: 30 kB\n')
        self.assertEqual(memory_metrics(fields)[1],200*1024)
        self.assertIn('estimated',memory_metrics(fields)[2])
        self.assertIsNone(memory_metrics({'MemTotal':1024})[1])
    def test_restricted(self):
        with tempfile.TemporaryDirectory() as d, patch('resource_monitor.read_text',return_value=''), patch('resource_monitor.os.getloadavg',side_effect=OSError('denied')), patch('resource_monitor.os.statvfs',side_effect=PermissionError('denied')):
            m=ResourceMonitor(d)
            cards={c['id']:c for c in m.snapshot(2,{'running':1,'queued':8})['cards']}
            for key in ('cpu','ram','swap','storage','home','load','manager'):
                self.assertEqual(cards[key]['value'],'Unavailable',key)
                self.assertIsNone(cards[key]['percent'])
            self.assertEqual(cards['workers']['value'],'1 / 2 free')
            self.assertIn('8 queued',cards['workers']['detail'])
            self.assertEqual(m.snapshot(2,{'running':2})['cards'][0]['value'],'0 / 2 free')
    def test_storage(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNotNone(disk_card('storage','Storage',Path(d))['percent'])
            self.assertIsNone(disk_card('storage','Storage',Path(d)/'missing')['percent'])
    def test_cache(self):
        with tempfile.TemporaryDirectory() as d:
            m=ResourceMonitor(d)
            a=m.snapshot(2,{})
            b=m.snapshot(2,{'running':2})
            self.assertEqual(a['sampled_at'],b['sampled_at'])
            self.assertEqual(a['cards'][1:],b['cards'][1:])
            self.assertEqual(b['cards'][0]['value'],'0 / 2 free')
            # Force the cache interval to elapse without a wall clock delay.
            m.last_sample -= 3
            self.assertGreaterEqual(m.snapshot(2,{})['sampled_at'],b['sampled_at'])

if __name__=='__main__': unittest.main(verbosity=2)
