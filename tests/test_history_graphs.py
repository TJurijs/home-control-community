from datetime import datetime,timezone
import tempfile
from pathlib import Path
import unittest
from network_dashboard.telemetry import Telemetry

class GraphHistoryTests(unittest.TestCase):
    def test_real_endpoint_samples_survive_bounded_downsampling(self):
        with tempfile.TemporaryDirectory() as folder:
            t=Telemetry(Path(folder)/'history.sqlite3');stamp=datetime.now(timezone.utc).isoformat()
            with t._db() as db:
                db.executemany('INSERT INTO measurements(collected_at,device,metric,value_json,reported_at,source) VALUES(?,?,?,?,?,?)',[(stamp,'room','temperature',str(i),stamp,'fixture') for i in range(3000)])
            result=t.graph_history('room',['temperature'],24);points=result['series'][0]['points']
            self.assertLessEqual(len(points),1001);self.assertEqual((points[0]['value'],points[-1]['value']),(0,2999))
            self.assertEqual(result['metrics'],['temperature'])
            self.assertEqual(t.graph_history('missing',[],24)['metrics'],[])
            with self.assertRaises(ValueError):t.graph_history('room',['x']*9,24)
            with self.assertRaises(ValueError):t.graph_history('room',[],9999)
