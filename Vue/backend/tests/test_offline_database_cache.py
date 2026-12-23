import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from simlibs_ui import offline_database


def _write_valid_element(root: Path, element: str = 'Fe'):
    # Minimal valid I and II CSVs with matching wavelength and energy delta (1e8 / 5000 = 20000 cm^-1)
    csv_body = (
        'idx,wavelength,aki,energy,c4,c5,c6,g\n'
        '1,5000.0,1.0,0.0,0,0,0,1\n'
        '2,5000.0,1.0,20000.0,0,0,0,3\n'
    )
    (root / f'{element}I.csv').write_text(csv_body, encoding='utf-8')
    (root / f'{element}II.csv').write_text(csv_body, encoding='utf-8')
    meta_path = root / 'simlibs-atomic-metadata.json'
    meta = json.loads(meta_path.read_text(encoding='utf-8')) if meta_path.is_file() else {'elements': {}}
    meta['elements'][element] = {
        'atomic_mass_u': 55.845,
        'first_ionization_eV': 7.9024,
        'source_url': 'https://physics.nist.gov/PhysRefData/ASD/lines_form.html',
        'response_sha256': 'a' * 64,
    }
    meta_path.write_text(json.dumps(meta), encoding='utf-8')


class TestOfflineDatabaseCache(unittest.TestCase):
    def test_inspect_library_caches_unchanged_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            _write_valid_element(tmp_path, 'Fe')
            with mock.patch.object(offline_database, 'parse_file', wraps=offline_database.parse_file) as spy_parse, \
                 mock.patch.object(offline_database, 'library_signature', wraps=offline_database.library_signature) as spy_sig:
                first = offline_database.inspect_library(tmp_path)
                self.assertTrue(first['ready'])
                self.assertEqual(first['elements'], ['Fe'])
                self.assertEqual(spy_parse.call_count, 2)
                self.assertEqual(spy_sig.call_count, 1)

                # Mutate returned dict to ensure cache returns an isolated copy
                first['elements'].append('MUTATED')

                second = offline_database.inspect_library(tmp_path)
                self.assertEqual(second['elements'], ['Fe'])
                self.assertEqual(second['signature'], first['signature'])
                self.assertEqual(spy_parse.call_count, 2)
                self.assertEqual(spy_sig.call_count, 1)

    def test_inspect_library_invalidates_on_file_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            _write_valid_element(tmp_path, 'Fe')
            r1 = offline_database.inspect_library(tmp_path)
            self.assertEqual(r1['elements'], ['Fe'])

            # Add a second element -> cache must invalidate immediately
            _write_valid_element(tmp_path, 'Cu')
            r2 = offline_database.inspect_library(tmp_path)
            self.assertEqual(r2['elements'], ['Cu', 'Fe'])
            self.assertNotEqual(r2['signature'], r1['signature'])

            # Modify an existing file with bumped mtime_ns -> cache must invalidate
            fe_path = tmp_path / 'FeI.csv'
            st_before = fe_path.stat()
            fe_path.write_text(fe_path.read_text(encoding='utf-8') + '\n', encoding='utf-8')
            os.utime(fe_path, ns=(st_before.st_atime_ns, st_before.st_mtime_ns + 10_000_000))
            r3 = offline_database.inspect_library(tmp_path)
            self.assertNotEqual(r3['signature'], r2['signature'])

    def test_inspect_library_recovers_when_missing_dir_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'late_db'
            r1 = offline_database.inspect_library(target)
            self.assertFalse(r1['ready'])

            target.mkdir()
            _write_valid_element(target, 'Fe')
            r2 = offline_database.inspect_library(target)
            self.assertTrue(r2['ready'])
            self.assertEqual(r2['elements'], ['Fe'])


if __name__ == '__main__':
    unittest.main()
