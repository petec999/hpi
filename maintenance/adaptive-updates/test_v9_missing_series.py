"""Regression cases for partial Recorder coverage. All sensor IDs are synthetic."""
from test_pilot_v9 import _h9_stats, _h9_library, NS, Mock, unittest
from unittest.mock import MagicMock

class Coverage(unittest.TestCase):
    def setUp(self):
        self.lib=_h9_library('sensor.test_indoor')
        self.lib.IDS=['sensor.a','sensor.b']
        self.lib.SENSORS['room']='sensor.a'
        self.end=self.lib.utc('2026-01-02T00:00:00Z')
        self.reply=MagicMock()
        self.rt=NS(_indoor_event=NS(_minus_ha_probe=('test',{})),g={'requests':Mock()})
        self.rt.g['requests'].post.return_value.__enter__=Mock(return_value=self.reply)
        self.rt.g['requests'].post.return_value.__exit__=Mock(return_value=False)
        self.sample=dict(start=(self.end-self.lib.HOUR).isoformat(),mean=12)

    def read(self,tab,historical):
        self.reply.json.return_value={'service_response':{'statistics':tab}}
        return _h9_stats(self.rt,self.lib,self.end-self.lib.HOUR,self.end,'hour',historical=historical)

    def test_absent_history(self):
        self.assertEqual(self.read({'sensor.a':[self.sample]},True),{'sensor.a':[self.sample],'sensor.b':[]})

    def test_absent_live(self):
        for tab in [{'sensor.a':[self.sample]}, {'sensor.a':[self.sample],'sensor.b':[]}]:
            with self.assertRaisesRegex(ValueError,'incomplete_live_statistics'):
                self.read(tab,False)

    def test_broken_reply(self):
        for tab in [None,{}, {'sensor.c':[self.sample]}]:
            with self.assertRaisesRegex(ValueError,'no_statistics'):
                self.read(tab,True)

if __name__=='__main__':
    unittest.main()
