import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from simlibs_ui.spectrum_browser import BrowserStore
import requests as real_requests

from simlibs_ui.spectrum_peak_analysis import (
    identify_local,
    identify_nist,
    parse_nist_tsv,
    _safe_url,
    _nist_params,
    NIST_LINES_URL,
)

ALI = (
    b'Intensity,Wavelength (?),Aki,Energy,Configurations,Terms,J,g\n'
    b',,(108s-1),Levels (cm -1 ),,,,\n'
    b'1000,3961.52,1.2e8,0,3p,1S,0,1\n'
    b'1000,3961.40,5.0e7,2.0,3p,1P,1,3\n'
    b'1000,5000.00,1.0e8,0,3p,1S,0,1\n'
)


def _write_library(directory: Path, name: str, data: bytes) -> None:
    (directory / name).write_bytes(data)


class LocalLibraryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        _write_library(self.root, 'AlI.csv', ALI)

    def tearDown(self):
        self._tmp.cleanup()

    def test_match_sort_and_drift_free_fields(self):
        result = identify_local(396.15, 0.1, str(self.root))
        self.assertEqual(result['truncated'], False)
        self.assertEqual(result['total_matched'], 2)
        self.assertEqual(len(result['candidates']), 2)
        first, second = result['candidates']
        self.assertAlmostEqual(first['wavelength_nm'], 396.152)
        self.assertAlmostEqual(first['abs_delta_nm'], 0.002)
        self.assertAlmostEqual(second['wavelength_nm'], 396.14)
        self.assertAlmostEqual(second['abs_delta_nm'], 0.01)
        self.assertEqual(first['element'], 'Al')
        self.assertEqual(first['species'], 'I')
        self.assertEqual(first['label'], 'Al I')
        self.assertEqual(first['wavelength_medium'], 'library')
        self.assertEqual(first['wavelength_kind'], 'library')
        self.assertEqual(first['intensity'], '')
        self.assertTrue(first['aki'])
        self.assertEqual(result['library_elements_count'], 1)

    def test_cache_reuses_and_invalidates_on_change(self):
        first = identify_local(396.15, 0.1, str(self.root))
        _write_library(self.root, 'AlI.csv', ALI + b'1000,3961.55,9.9e7,0,3p,1S,0,1\n')
        second = identify_local(396.15, 0.1, str(self.root))
        self.assertEqual(second['total_matched'], 3)
        self.assertNotEqual(len(first['candidates']), len(second['candidates']))

    def test_truncation_reports_truncated(self):
        rows = b''.join(b'1000,3961.50,1.0e8,0,3p,1S,0,1\n' for _ in range(250))
        _write_library(self.root, 'AlI.csv', b'Intensity,Wavelength (?),Aki,Energy,Configurations,Terms,J,g\n,,(108s-1),Levels (cm -1 ),,,,\n' + rows)
        result = identify_local(396.15, 0.1, str(self.root))
        self.assertTrue(result['truncated'])
        self.assertEqual(len(result['candidates']), 200)
        self.assertEqual(result['total_matched'], 250)

    def test_missing_directory_raises(self):
        with self.assertRaises(ValueError):
            identify_local(396.15, 0.1, str(self.root / 'nope'))


NIST_TSV = (
    'element\tsp_num\tobs_wl_air(nm)\tunc_obs_wl\tritz_wl_air(nm)\tunc_ritz_wl\tintens\tAki(s^-1)\tAcc\tEi(eV)\tEk(eV)\tconf_i\tterm_i\tJ_i\tconf_k\tterm_k\tJ_k\tg_i\tg_k\tType\ttp_ref\tline_ref\n'
    'Al\t1\t396.09089+\t0.0003\t396.0907\t0.0003\t180w\t4.2e7\t1.0\t0.000\t3.861\t3s23p\t1S0\t0\t3s24s\t1S0\t0\t1\t1\tE1\tTP1\tLR1\n'
    'Al\t2\t396.152\t0.001\t396.152\t0.001\t120\t1.0e7\t2.0\t5.986\t0.000\t3s23p\t1S0\t0\t3s24s\t1S0\t0\t1\t1\tE1\tTP2\tLR2\n'
    'Fe\t1\t396.150\t0.001\t396.150\t0.001\t90\t\t\t\t\t\t\t\t\t\t\t\t\t\t\t\t\t\n'
)


NIST_QUOTED_TSV = (
    'element\tsp_num\tobs_wl_air(nm)\tunc_obs_wl\tritz_wl_air(nm)\tunc_ritz_wl\tintens\tAki(s^-1)\tAcc\tEi(eV)\tEk(eV)\tconf_i\tterm_i\tJ_i\tconf_k\tterm_k\tJ_k\tg_i\tg_k\tType\ttp_ref\tline_ref\n'
    'Al\t1\t"396.1520"\t"0.0010"\t""\t""\t"26"\t""\t""\t"9.85e+07"\t"0.000"\t"3s2"\t"1S0"\t"0"\t"3s3p"\t"1P1"\t"1"\t"1"\t"1"\t"E1"\t"TP1"\t"LR1"\n'
    'Ce\t2\t"396.091"\t"0.0010"\t"396.09089+"\t""\t"180w"\t"1.52e+06"\t""\t"5.986"\t"0.000"\t"3s2"\t"1S0"\t"0"\t"3s3p"\t"1P1"\t"1"\t"1"\t"1"\t"E1"\t"TP2"\t"LR2"\n'
)


class FakeResponse:
    def __init__(self, payload: bytes, url: str | None = None):
        self._payload = payload
        self.url = url if url is not None else real_requests.Request('GET', NIST_LINES_URL, params=_nist_params(396.15, 0.1)).prepare().url
        self.status_code = 200
        self.headers = {'Content-Type': 'text/html'}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, chunk_size):
        yield self._payload


class NistTests(unittest.TestCase):
    def test_parse_air_suffix_and_sorting(self):
        rows = parse_nist_tsv(NIST_TSV, 396.15)
        self.assertEqual(len(rows), 3)
        first = rows[0]
        self.assertEqual(first['element'], 'Al')
        self.assertEqual(first['species'], 'I')
        self.assertEqual(first['wavelength_medium'], 'air')
        self.assertEqual(first['wavelength_kind'], 'obs')
        self.assertAlmostEqual(first['wavelength_nm'], 396.09089)
        self.assertEqual(first['intensity'], '180w')
        self.assertEqual(first['aki_unit'], 's^-1')
        self.assertEqual(first['energy'], '0.000 - 3.861')
        self.assertEqual(first['configuration'], '3s23p -> 3s24s')
        self.assertEqual(first['term'], '1S0 -> 1S0')
        self.assertEqual(first['j'], '0 -> 0')
        self.assertEqual(first['g'], '1 / 1')
        self.assertEqual(first['acc'], '1.0')
        self.assertEqual(first['line_ref'], 'LR1')
        self.assertEqual(first['tp_ref'], 'TP1')

    def test_vac_column_and_max_stage_filter(self):
        vac = NIST_TSV.replace('obs_wl_air(nm)', 'obs_wl_vac(nm)').replace('ritz_wl_air(nm)', 'ritz_wl_vac(nm)')
        rows = parse_nist_tsv(vac, 396.15)
        self.assertEqual(rows[0]['wavelength_medium'], 'vac')
        with patch('simlibs_ui.spectrum_peak_analysis._fetch_nist', return_value=vac.encode()):
            result = identify_nist(396.15, 0.1, max_stage=1)
            result_all = identify_nist(396.15, 0.1, max_stage=None)
        self.assertEqual({r['species'] for r in result['candidates']}, {'I'})
        self.assertEqual(len(result_all['candidates']), 3)

    def test_empty_response_is_not_an_error(self):
        empty = 'element\tsp_num\tobs_wl_air(nm)\tritz_wl_air(nm)\nNo lines are available for the specified limits.\n'
        with patch('simlibs_ui.spectrum_peak_analysis._fetch_nist', return_value=empty.encode()):
            result = identify_nist(396.15, 0.1)
        self.assertEqual(result['candidates'], [])
        self.assertEqual(result['total_matched'], 0)
        self.assertFalse(result['truncated'])
        self.assertEqual(parse_nist_tsv(empty, 396.15), [])

    def test_url_whitelist_rejects_bad_urls(self):
        for url in ('http://physics.nist.gov/cgi-bin/ASD/lines1.pl', 'https://physics.nist.gov/other.pl', 'https://physics.nist.gov/cgi-bin/ASD/lines1.pl?x=1'):
            with self.assertRaises(ValueError):
                _safe_url(url)

    def test_network_error_is_wrapped(self):
        import requests as real_requests
        with patch('simlibs_ui.spectrum_peak_analysis.requests.get', side_effect=real_requests.ConnectionError('boom')):
            with self.assertRaises(ValueError):
                identify_nist(396.15, 0.1)

    def test_quoted_tsv_fields_are_parsed(self):
        rows = parse_nist_tsv(NIST_QUOTED_TSV, 396.15)
        self.assertEqual(len(rows), 2)
        al, ce = rows
        self.assertEqual(al['element'], 'Al')
        self.assertEqual(al['species'], 'I')
        self.assertAlmostEqual(al['wavelength_nm'], 396.152)
        self.assertEqual(al['intensity'], '26')
        self.assertEqual(al['aki'], '')
        self.assertEqual(al['aki_unit'], 's^-1')
        self.assertEqual(al['energy'], '9.85e+07 - 0.000')
        self.assertEqual(al['configuration'], '3s2 -> 3s3p')
        self.assertEqual(al['term'], '1S0 -> 1P1')
        self.assertEqual(al['j'], '0 -> 1')
        self.assertEqual(al['g'], '1 / 1')
        self.assertEqual(al['acc'], '')
        self.assertEqual(al['line_ref'], 'LR1')
        self.assertEqual(al['tp_ref'], 'TP1')
        self.assertEqual(ce['element'], 'Ce')
        self.assertEqual(ce['species'], 'II')
        self.assertAlmostEqual(ce['wavelength_nm'], 396.091)
        self.assertEqual(ce['intensity'], '180w')
        self.assertEqual(ce['aki'], '1.52e+06')
        self.assertEqual(ce['wavelength_kind'], 'obs')

    def test_fetch_accepts_query_string_response_url(self):
        expected = real_requests.Request('GET', NIST_LINES_URL, params=_nist_params(396.15, 0.1)).prepare().url
        self.assertIn('low_w=', expected)
        with patch('simlibs_ui.spectrum_peak_analysis.requests.get', return_value=FakeResponse(NIST_TSV.encode(), url=expected)):
            result = identify_nist(396.15, 0.1)
        self.assertGreater(len(result['candidates']), 0)
        self.assertEqual(result['source_label'], 'NIST ASD Lines (online)')

    def test_fetch_rejects_redirect_or_bad_url(self):
        bad_urls = (
            'https://physics.nist.gov/cgi-bin/ASD/lines1.pl?spectra=&low_w=396.050000',
            'https://physics.nist.gov/other.pl?spectra=&low_w=396.050000',
            'http://physics.nist.gov/cgi-bin/ASD/lines1.pl?spectra=&low_w=396.050000',
            'https://physics.nist.gov/cgi-bin/ASD/lines1.pl#frag',
        )
        for url in bad_urls:
            with patch('simlibs_ui.spectrum_peak_analysis.requests.get', return_value=FakeResponse(NIST_TSV.encode(), url=url)):
                with self.assertRaises(ValueError):
                    identify_nist(396.15, 0.1)


class StorePeakIdentifyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        _write_library(self.root, 'AlI.csv', ALI)
        self.settings = {'line_database': str(self.root)}

    def tearDown(self):
        self._tmp.cleanup()

    def _call(self, body):
        return BrowserStore().call('peak-identify', body, self.settings)

    def test_valid_local_query(self):
        result = self._call({'source': 'local', 'wavelength_nm': 396.15, 'tolerance_nm': 0.1})
        self.assertEqual(result['total_matched'], 2)

    def test_valid_nist_query_with_max_stage(self):
        with patch('simlibs_ui.spectrum_peak_analysis._fetch_nist', return_value=NIST_TSV.encode()):
            result = self._call({'source': 'nist', 'wavelength_nm': 396.15, 'tolerance_nm': 0.1, 'max_stage': 1})
        self.assertEqual(len(result['candidates']), 2)
        self.assertEqual({r['species'] for r in result['candidates']}, {'I'})

    def test_rejects_unknown_and_path_fields(self):
        for body in (
            {'source': 'local', 'wavelength_nm': 396.15, 'tolerance_nm': 0.1, 'element': 'Al'},
            {'source': 'local', 'wavelength_nm': 396.15, 'tolerance_nm': 0.1, 'path': 'x'},
            {'source': 'web', 'wavelength_nm': 396.15, 'tolerance_nm': 0.1},
            {'source': 'local', 'wavelength_nm': 0, 'tolerance_nm': 0.1},
            {'source': 'local', 'wavelength_nm': 396.15, 'tolerance_nm': 10},
            {'source': 'local', 'wavelength_nm': 396.15, 'tolerance_nm': 0.1, 'max_stage': True},
            {'source': 'local', 'wavelength_nm': 396.15, 'tolerance_nm': 0.1, 'max_stage': 11},
        ):
            with self.assertRaises(ValueError):
                self._call(body)


if __name__ == '__main__':
    unittest.main()
