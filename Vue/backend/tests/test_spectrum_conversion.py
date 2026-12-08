import base64
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile
from simlibs_ui.spectrum_browser import parse, select, _xlsx
from simlibs_ui.spectrum_conversion import encode, convert_one, convert_merge, execute_conversion, SCHEMA, _ava_xlsx

REF=Path(__file__).parents[2]/'.ai-workflow/20261117-spectrum-browser/references'
def source(raw=b'wave,a,b\n400,-2,7\n401,3,-8\n',name='测量.csv',options=None,provenance=None):
    doc=parse(raw,name); options=options or {'start':2,'x':0,'y':[1,2],'unit':'nm'}
    measurement=select(doc,options)
    if provenance is not None: measurement['provenance']['selection']['metadata']=provenance
    return dict(name=name,sha256=doc['sha256'],format=doc['format'],selection=options,measurement=measurement,metadata=doc.get('metadata',{}),raw_base64=base64.b64encode(raw).decode())

class ConversionTests(unittest.TestCase):
    def test_csv_and_xlsx_avasoft8_six_row_header_no_json_sidecars(self):
        provenance={'integration_ms':0.01,'averages':10,'smoothing':0}
        for unit in ('nm','pixel'):
            s=source(options={'start':2,'x':0,'y':[1,2],'unit':unit},provenance=provenance)
            for target in ('csv','xlsx'):
                data,profile=encode(s,target);self.assertEqual(data,encode(s,target)[0]);self.assertIn('float64',profile)
                self.assertNotIn(b'SimLIBS-Metadata',data)
                if target=='csv':
                    text=data.decode('utf-8-sig').splitlines()
                    self.assertEqual(text[0],'Filename-->,测量.csv (1: a),测量.csv (2: b)')
                    self.assertEqual(text[1],'Mode/Unit-->')
                    self.assertEqual(text[2],'Int.time[ms]-->,0.01,0.01')
                    self.assertEqual(text[3],'NrOfAverages-->,10,10')
                    self.assertEqual(text[4],'Smoothing-->,0,0')
                    self.assertEqual(text[5],'Pixel' if unit=='pixel' else 'Wavelength [nm]')
                    self.assertEqual(text[6],'400.0,-2.0,7.0');self.assertEqual(text[7],'401.0,3.0,-8.0')
                else:
                    tables=_xlsx(data);self.assertEqual(len(tables),1)
                    rows=[r[1] for r in tables[0]['rows']]
                    self.assertEqual(rows[0][0],'Filename-->');self.assertEqual(rows[0][1:],['测量.csv (1: a)','测量.csv (2: b)'])
                    self.assertEqual(rows[5][0],'Pixel' if unit=='pixel' else 'Wavelength [nm]')
                    self.assertEqual(rows[6][:4],['400.0','-2.0','7.0'])
                with tempfile.TemporaryDirectory() as temp:
                    result=convert_one(s,target,temp)
                    self.assertEqual(result['output_sha256'],hashlib.sha256(Path(result['output_path']).read_bytes()).hexdigest());self.assertEqual(result['curves'],2)
                    outputs=list(Path(temp).iterdir())
                    self.assertEqual([p.suffix for p in outputs],[target and '.'+target]);self.assertEqual([p.suffix for p in outputs if p.suffix=='.json'],[])

    def test_missing_integration_defaults_blank_and_smoothing_zero(self):
        s=source()
        data,profile=encode(s,'csv')
        text=data.decode('utf-8-sig').splitlines()
        self.assertEqual(text[2],'Int.time[ms]-->,,');self.assertEqual(text[3],'NrOfAverages-->,,')
        self.assertEqual(text[4],'Smoothing-->,,')
        s2=source(provenance={'integration_ms':0.5})
        text=encode(s2,'csv')[0].decode('utf-8-sig').splitlines()
        self.assertEqual(text[2],'Int.time[ms]-->,0.5,0.5');self.assertEqual(text[3],'NrOfAverages-->,,')
        self.assertEqual(text[4],'Smoothing-->,0,0')

    def test_merge_one_file_per_column_and_axis_conflict_reported(self):
        a=source(name='a.csv');b=source(raw=b'wave,c\n400,5\n401,6\n',name='b.csv',options={'start':2,'x':0,'y':[1],'unit':'nm'})
        with tempfile.TemporaryDirectory() as temp:
            result=convert_merge([a,b],'csv',temp)
            self.assertEqual(result['status'],'completed');self.assertEqual(result['curves'],3)
            outputs=list(Path(temp).iterdir());self.assertEqual(len(outputs),1);self.assertTrue(outputs[0].name.endswith('-merged.csv'))
            text=outputs[0].read_text(encoding='utf-8-sig').splitlines()
            self.assertEqual(text[0],'Filename-->,a.csv (1: a),a.csv (2: b),b.csv')
            self.assertEqual(text[6],'400.0,-2.0,7.0,5.0');self.assertEqual(text[7],'401.0,3.0,-8.0,6.0')
            self.assertEqual([p.suffix for p in outputs if p.suffix=='.json'],[])
            result=convert_merge([a,b],'xlsx',temp);self.assertEqual(result['status'],'completed')
            self.assertEqual(len(list(Path(temp).glob('*-merged.xlsx'))),1)
        shifted=source(raw=b'wave,c\n400.5,5\n401.5,6\n',name='c.csv',options={'start':2,'x':0,'y':[1],'unit':'nm'})
        with self.assertRaisesRegex(ValueError,'波长/像素轴不一致'):convert_merge([a,shifted],'csv',tempfile.mkdtemp())
        other_unit=source(raw=b'wave,c\n400,5\n401,6\n',name='d.csv',options={'start':2,'x':0,'y':[1],'unit':'pixel'})
        with self.assertRaisesRegex(ValueError,'单位不一致'):convert_merge([a,other_unit],'csv',tempfile.mkdtemp())

    def test_xlsx_more_than_26_columns_roundtrips(self):
        columns=[dict(name='c'+str(i),integration_ms=None,averages=None,smoothing=None,ys=[float(i),float(i+1)]) for i in range(27)]
        data,profile=_ava_xlsx(columns,[400.0,401.0],'nm')
        tables=_xlsx(data);self.assertEqual(len(tables),1)
        header=[r[1] for r in tables[0]['rows']][0]
        self.assertEqual(len(header),28)
        self.assertEqual(header[26],'c25');self.assertEqual(header[27],'c26')
        self.assertEqual([r[1] for r in tables[0]['rows']][6][27],'26.0')

    def test_merge_execute_conversion_completed_and_cancel(self):
        a=source(name='a.csv');b=source(raw=b'wave,c\n400,5\n401,6\n',name='b.csv',options={'start':2,'x':0,'y':[1],'unit':'nm'})
        with tempfile.TemporaryDirectory() as temp:
            output=Path(temp)/'output';manifest_dir=Path(temp)/'manifest';events=[]
            manifest=execute_conversion([a,b],'csv',output,lambda *a,**k:events.append((a,k)),lambda:False,manifest_output=manifest_dir,merge=True)
            m=json.loads(Path(manifest).read_text(encoding='utf-8'))
            self.assertEqual(m['status'],'completed');self.assertEqual(m['requested'],1);self.assertEqual(len(m['files']),1)
            self.assertEqual(m['files'][0]['status'],'completed');self.assertNotIn('cancelled',[f['status'] for f in m['files']])
            self.assertEqual([p.suffix for p in output.iterdir()],['.csv']);self.assertEqual([p.suffix for p in output.iterdir() if p.suffix=='.json'],[])
            progress=[event for event in events if event[0][0]=='progress'];self.assertEqual([item[1]['total'] for item in progress],[1,1])
        with tempfile.TemporaryDirectory() as temp:
            manifest=execute_conversion([a,b],'csv',Path(temp)/'output',lambda *a,**k:None,lambda:True,manifest_output=Path(temp)/'manifest',merge=True)
            m=json.loads(Path(manifest).read_text(encoding='utf-8'))
            self.assertEqual(m['status'],'cancelled');self.assertEqual(len(m['files']),1);self.assertEqual(m['files'][0]['status'],'cancelled')
            self.assertEqual(m['files'][0]['error'],'用户取消，未执行')

    def test_per_source_outputs_and_manifest_dirs(self):
        a=source(name='a.csv');b=source(raw=b'wave,c\n400,5\n401,6\n',name='b.csv',options={'start':2,'x':0,'y':[1],'unit':'nm'})
        with tempfile.TemporaryDirectory() as temp:
            dir_a=Path(temp)/'a';dir_b=Path(temp)/'b'
            manifest=execute_conversion([a,b],'csv',Path(temp)/'ignored',lambda *a,**k:None,lambda:False,manifest_output=Path(temp)/'manifest',per_source_outputs=[str(dir_a),str(dir_b)])
            m=json.loads(Path(manifest).read_text(encoding='utf-8'))
            self.assertEqual(m['output_dirs'],[str(dir_a.resolve()),str(dir_b.resolve())])
            self.assertEqual(m['output_dir'],f'{dir_a.resolve()} 等 2 个目录')
            self.assertEqual([p.name for p in dir_a.iterdir()],['01-a.csv'])
            self.assertEqual([p.name for p in dir_b.iterdir()],['02-b.csv'])
            self.assertEqual(m['files'][0]['output_dir'],str(dir_a.resolve()))
            self.assertEqual(m['files'][1]['output_dir'],str(dir_b.resolve()))
            self.assertEqual(Path(manifest).parent,Path(temp)/'manifest')
        with tempfile.TemporaryDirectory() as temp:
            manifest=execute_conversion([a],'csv',Path(temp)/'out',lambda *a,**k:None,lambda:False,manifest_output=Path(temp)/'manifest')
            m=json.loads(Path(manifest).read_text(encoding='utf-8'))
            self.assertEqual(m['output_dirs'],[str((Path(temp)/'out').resolve())])
            self.assertEqual(m['output_dir'],str((Path(temp)/'out').resolve()))
        with tempfile.TemporaryDirectory() as temp:
            out=Path(temp)/'merged'
            manifest=execute_conversion([a,b],'csv',out,lambda *a,**k:None,lambda:False,manifest_output=Path(temp)/'manifest',merge=True)
            m=json.loads(Path(manifest).read_text(encoding='utf-8'))
            self.assertEqual(m['output_dir'],str(out.resolve()))
            self.assertEqual(m['output_dirs'],[str(out.resolve())])
            self.assertTrue(list(out.glob('*-merged.csv')))
        with self.assertRaises(ValueError):execute_conversion([a,b],'csv',Path(tempfile.mkdtemp()),lambda *a,**k:None,lambda:False,per_source_outputs=[str(Path(tempfile.mkdtemp()))])
        with self.assertRaises(ValueError):execute_conversion([a,b],'csv',Path(tempfile.mkdtemp()),lambda *a,**k:None,lambda:False,per_source_outputs=['relative/dir'])
        with self.assertRaises(ValueError):execute_conversion([a,b],'csv',Path(tempfile.mkdtemp()),lambda *a,**k:None,lambda:False,manifest_output=Path(temp)/'m',merge=True,per_source_outputs=[str(Path(tempfile.mkdtemp()))])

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

    def test_converted_csv_reimports_as_avasoft8_with_defaults(self):
        s=source(provenance={'integration_ms':0.01,'averages':10})
        with tempfile.TemporaryDirectory() as temp:
            result=convert_one(s,'csv',temp);path=Path(result['output_path'])
            doc=parse(path.read_bytes(),path.name)
            measurement=select(doc,{'sheet':0,'unit':'nm','duplicates':'error','frame':'','curves':[]})
            self.assertEqual(measurement['xs'],[400.0,401.0]);self.assertEqual(measurement['curves'][0]['ys'],[-2.0,3.0]);self.assertEqual(measurement['curves'][1]['ys'],[7.0,-8.0])
            self.assertEqual(measurement['xs'],[400.0,401.0]);self.assertEqual(measurement['curves'][0]['ys'],[-2.0,3.0]);self.assertEqual(measurement['curves'][1]['ys'],[7.0,-8.0])

if __name__=='__main__':unittest.main()
