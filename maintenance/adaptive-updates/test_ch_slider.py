import unittest
from unittest.mock import Mock
from types import SimpleNamespace as NS
import test_g12w as g
from test_g12w import ts
class Slider(unittest.TestCase):
    init=g.Tariff.init
    advance=g.Tariff.advance
    qualify=g.Tariff.qualify
    def setUp(self):
        g.Tariff.setUp(self)
        self.rt.g.update(heatingcurve='manual',queue_pub=Mock(),PyHaier=Mock())
        self.cl=Mock(_client_id=b'hpi')
        self.rt.g['services']=[self.cl]
        self.rt.g['PyHaier'].GetCHTemp.return_value=29
        self.rt.frames['R101']=(self.now,[0]*6)
        self.wall=ts(2027,1,1,9)
        self.j.ch_link()
        self.advance()
    def choose(self,v,retain=False):
        self.j.ch_receive(self.cl,None,NS(payload=str(v).encode(),retain=retain))
        self.advance()
    def test_echo(self):
        self.rt.g['queue_pub']('settemp',29.8)
        self.j.ch_pub.assert_called_with('settemp',29.)
        self.cl.message_callback_add.assert_called_once_with('hpi/ch/target_temp/set',self.j.ch_receive)
    def test_direct(self):
        self.rt.g['heatingcurve']='directly'
        self.choose(30)
        self.cl.on_message.assert_called_once()
        self.cmd.assert_not_called()
    def test_half_and_end(self):
        self.choose(30.5)
        self.cmd.assert_called_once_with('heat',30.5,'1')
        self.s.target=30.5
        self.advance()
        self.assertEqual(self.j.tariff_status()['confirmed_target'],30.5)
        self.assertEqual(self.j.ch_hold[3],ts(2027,1,4,6))
        self.advance(ts(2027,1,4,6)-self.wall)
        self.assertIsNone(self.j.ch_hold)
        self.assertEqual(self.cmd.call_args.args[1],29)
    def test_base_changes(self):
        self.choose(28.5)
        self.s.target=28.5
        self.advance()
        self.base=30
        self.advance(20)
        self.assertIsNone(self.j.ch_hold)
        self.assertEqual(self.cmd.call_args.args[1],30)
    def test_peak(self):
        self.wall=ts(2027,1,4,7)
        self.choose(31)
        self.assertEqual(self.j.ch_hold[3],ts(2027,1,4,13))
        self.assertEqual(self.cmd.call_args.args[1],31)
    def test_zero(self):
        self.wall=ts(2027,1,4,7)
        self.choose(29)
        self.advance()
        self.cmd.assert_not_called()
    def test_reject(self):
        self.choose(31,True)
        self.choose(55)
        self.choose('nan')
        self.cmd.assert_not_called()
    def test_restart(self):
        self.choose(29.5)
        self.init()
        self.assertEqual(self.j.state,'return')
    def test_switch(self):
        self.wall=ts(2027,1,4,7)
        self.advance()
        self.s.target=28
        self.advance()
        self.choose(31)
        self.advance(18)
        self.assertEqual(self.cmd.call_args.args[1],29)
        self.s.target=29
        self.advance(20)
        self.advance()
        self.assertEqual(self.cmd.call_args.args[1],31)
    def test_tap(self):
        self.choose(29.1)
        self.cmd.assert_called_once_with('heat',29.5,'1')
