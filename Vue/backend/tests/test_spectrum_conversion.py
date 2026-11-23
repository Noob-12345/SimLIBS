import base64
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile
from simlibs_ui.spectrum_browser import parse, select, _xlsx
from simlibs_ui.spectrum_conversion import encode,convert_one,execute_conversion,SCHEMA

REF=Path(__file__).parents[2]/'.ai-workflow/20261117-spectrum-browser/references'
def source(raw=b'wave,a,b\n400,-2,7\n401,3,-8\n',name='测量.csv',options=None):
    doc=parse(raw,name); options=options or {'start':2,'x':0,'y':[1,2],'unit':'nm'}
    return dict(name=name,sha256=doc['sha256'],format=doc['format'],selection=options,measurement=select(doc,options),metadata=doc.get('metadata',{}),raw_base64=base64.b64encode(raw).decode())

class ConversionTests(unittest.TestCase):
    def test_csv_and_xlsx_deterministic_all_curves_negative_metadata(self):
        for unit in ('nm','pixel'):
            s=source(options={'start':2,'x':0,'y':[1,2],'unit':unit})
            for target in ('csv','xlsx'):
                data,profile=encode(s,target);self.assertEqual(data,encode(s,target)[0]);self.assertIn('float64',profile)
                if target=='csv':
                    self.assertIn(b'-8.0',data);self.assertIn(b'SimLIBS-Metadata',data)
                else:
                    tables=_xlsx(data);self.assertEqual(len(tables),2);self.assertEqual(tables[0]['rows'][2][1],['401.0','3.0','-8.0']);self.assertEqual(json.loads(tables[1]['rows'][0][1][0])['unit'],unit)
                with tempfile.TemporaryDirectory() as temp:
                    result=convert_one(s,target,temp);self.assertEqual(result['output_sha256'],hashlib.sha256(Path(result['output_path']).read_bytes()).hexdigest());self.assertEqual(result['curves'],2)

    def test_binary_original_profiles_roundtrip_and_unsupported_fail(self):
        from simlibs_ui.spectrum_sif import decode
        if not REF.exists():self.skipTest('public fixtures unavailable')
        raw=(REF/'public.Raw8').read_bytes();s=source(raw,'instrument.raw8',{'frame':'0','curves':['scope','dark','reference']});data,profile=encode(s,'raw8');self.assertTrue(data.startswith(b'AVS'));self.assertIn('original-channel',profile)
        s['measurement']['curves'].pop()
        with self.assertRaisesRegex(ValueError,'未选曲线'):encode(s,'raw8')
        single=next((p for p in (REF/'raman1.sif',REF/'cli-0.sif') if len(decode(p.read_bytes())['frames'])==1),None)
        self.assertIsNotNone(single);d=decode(single.read_bytes());s=source(single.read_bytes(),'测量.sif',{'frame':d['frames'][0]['id'],'curves':['counts']});self.assertEqual(encode(s,'sif')[0],single.read_bytes())
        for target in ('raw8','sif'):
            with self.assertRaisesRegex(ValueError,'writer profile'):encode(source(),target)

    def test_validation_partial_failure_and_cancel(self):
        s=source()
        with self.assertRaises(ValueError):encode(s,'../../csv')
        s['measurement']['curves'][0]['ys'][0]=float('nan')
        with self.assertRaises(ValueError):encode(s,'csv')
        with tempfile.TemporaryDirectory() as temp:
            manifest=execute_conversion([source()], 'raw8',Path(temp)/'out',lambda *a,**k:None,lambda:False)
            self.assertEqual(json.loads(Path(manifest).read_text(encoding='utf-8'))['status'],'failed')
            manifest=execute_conversion([source()], 'csv',Path(temp)/'cancel',lambda *a,**k:None,lambda:True)
            m=json.loads(Path(manifest).read_text(encoding='utf-8'));self.assertEqual(m['status'],'cancelled');self.assertEqual(m['files'][0]['status'],'cancelled')

if __name__=='__main__':unittest.main()
