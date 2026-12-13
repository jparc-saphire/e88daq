import importlib.util
import pathlib
import unittest

spec = importlib.util.spec_from_file_location('chain', pathlib.Path(__file__).resolve().parents[1] / 'nestdaq' / 'scripts' / 'run-timeframe-chain.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

SETUP = {'data_sources': {'receiver': {}, 'hrtdc30': {}, 'hrtdc31': {}}}

class SourceSelectionTests(unittest.TestCase):
    def test_all_sources_in_setup_order(self):
        self.assertEqual(m.select_sources(SETUP), {'ReceiverSTF': 'receiver', 'Hrtdc30STF': 'hrtdc30', 'Hrtdc31STF': 'hrtdc31'})
    def test_subset_keeps_given_order(self):
        self.assertEqual(list(m.select_sources(SETUP, ['hrtdc31', 'receiver']).values()), ['hrtdc31', 'receiver'])
    def test_unknown_or_repeated_source_rejected(self):
        for names in (['hrtdc99'], ['receiver', 'receiver']):
            with self.assertRaises(ValueError):m.select_sources(SETUP, names)
    def test_colliding_names_rejected(self):
        with self.assertRaises(ValueError):m.select_sources({'data_sources': {'hr-tdc': {}, 'hr_tdc': {}}})
    def test_service_names(self):
        self.assertEqual(m.service_base('hrtdc-30'), 'Hrtdc30')


class EndpointFieldTests(unittest.TestCase):
    def test_buffer_only_between_the_time_frame_builder_and_the_file_sink(self):
        base = ['type', 'push', 'method', 'bind', 'autoSubChannel', 'false', 'waitForPeerConnection', 'false']
        self.assertEqual(m.endpoint_fields('TimeFrameBuilder', 'out', 'push', 'bind', 10000),
                         base + ['sndBufSize', '10000', 'rcvBufSize', '10000'])
        self.assertEqual(m.endpoint_fields('FileSink', 'in', 'push', 'bind', 10000)[-4:],
                         ['sndBufSize', '10000', 'rcvBufSize', '10000'])
        for svc, ch in (('TimeFrameBuilder', 'dqm'), ('TimeFrameBuilder', 'in'), ('FilterSink1', 'in'), ('Hrtdc30STF', 'out')):
            self.assertEqual(m.endpoint_fields(svc, ch, 'push', 'bind', 10000), base)
        self.assertEqual(m.endpoint_fields('TimeFrameBuilder', 'out', 'push', 'bind', 0), base)   # FairMQ default

    def test_live_monitor_has_its_own_short_queue_in_both_modes(self):
        for depth in (0,10000):
            for svc,ch in [('TimeFrameBuilder','monitor'),('OnlineMonitor','in')]:
                self.assertEqual(m.endpoint_fields(svc,ch,'push','bind',depth)[-4:],
                                 ['sndBufSize','4','rcvBufSize','4'])

    def test_default_is_about_five_seconds(self):
        self.assertEqual(m.TFB_OUT_BUFFER, 10000)


class FilterWindowArgs(unittest.TestCase):
    def test_none_given_uses_the_settings(self):
        self.assertEqual(m.filter_window_args(None, None, None), [])

    def test_windows_become_device_options(self):
        self.assertEqual(m.filter_window_args(10, 16, '-5,20'),
                         ['--window=10.0', '--mrpc-window=16.0', '--sc-mrpc-window=-5.0,20.0'])
        self.assertEqual(m.filter_window_args(None, None, '-5.5,20'), ['--sc-mrpc-window=-5.5,20.0'])
        self.assertEqual(m.filter_window_args(None, None, None, '-2100,-1700'), ['--e16-sc-window=-2100.0,-1700.0'])
        self.assertEqual(m.filter_window_args(None, None, None, None, '-1250,-950', 8.0003242, 500),
                         ['--b2tt-sc-gate=-1250.0,-950.0', '--b2tt-slope=8.0003242', '--b2tt-records=500'])

    def test_bad_windows_rejected(self):
        for args in ((0, None, None), (None, -1, None), (None, None, '20,-5'), (None, None, '5'), (None, None, 'a,b'),
                     (None, None, None, '-1700,-2100'), (None, None, None, '-1700'),
                     (None, None, None, None, '-950,-1250'), (None, None, None, None, None, 0), (None, None, None, None, None, None, 0)):
            with self.assertRaises(ValueError):
                m.filter_window_args(*args)


if __name__ == '__main__':unittest.main()
