import base64
import json
import tempfile
import unittest
from pathlib import Path

from simlibs_ui.spectrum_browser import BrowserStore
from simlibs_ui.spectrum_conversion import MAX_FILES, execute_conversion


class ConversionFixTests(unittest.TestCase):
    def test_capacity_is_one_to_one_hundred_and_manifest_is_private(self):
        self.assertEqual(MAX_FILES, 100)
        store = BrowserStore()
        info = store.call('import', {'name': 'one.csv', 'data': base64.b64encode(b'wave,y\n400,1\n401,2\n').decode()}, {})
        store.call('select', {'document': info['document'], 'options': {'start': 2, 'x': 0, 'y': [1], 'unit': 'nm'}}, {})
        sources = store.conversion_snapshot([info['document']])
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'visible'
            private = Path(temp) / 'job' / 'result'
            manifest_path = execute_conversion(sources, 'csv', output, lambda *args, **kwargs: None, lambda: False, private)
            self.assertEqual(Path(manifest_path).parent, private)
            self.assertTrue((output / '01-one.csv').is_file())
            self.assertFalse((output / 'manifest.json').exists())
            self.assertEqual(json.loads(Path(manifest_path).read_text(encoding='utf-8'))['output_dir'], str(output.resolve()))

    def test_duplicate_output_name_gets_safe_suffix(self):
        store = BrowserStore()
        info = store.call('import', {'name': 'same.csv', 'data': base64.b64encode(b'wave,y\n400,1\n401,2\n').decode()}, {})
        store.call('select', {'document': info['document'], 'options': {'start': 2, 'x': 0, 'y': [1], 'unit': 'nm'}}, {})
        sources = store.conversion_snapshot([info['document']])
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'visible'
            execute_conversion(sources, 'csv', output, lambda *args, **kwargs: None, lambda: False)
            execute_conversion(sources, 'csv', output, lambda *args, **kwargs: None, lambda: False)
            self.assertTrue((output / '01-same.csv').is_file())
            self.assertTrue((output / '01-same-2.csv').is_file())


if __name__ == '__main__':
    unittest.main()
