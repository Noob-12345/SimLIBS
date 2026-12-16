import base64
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from simlibs_ui.jobs import JobController
from simlibs_ui.settings import Settings
from simlibs_ui.spectrum_browser import BrowserStore


class ConversionJobTests(unittest.TestCase):
    def sources(self):
        store=BrowserStore();info=store.call('import',dict(name='job.csv',data=base64.b64encode(b'wave,y\n400,-2\n401,3').decode()),{})
        store.call('select',dict(document=info['document'],options={}),{})
        return store.conversion_snapshot([info['document']])

    def run_job(self,controller):
        messages=[];limit=time.monotonic()+25
        while controller.busy and time.monotonic()<limit:
            messages.extend(controller.poll());time.sleep(.04)
        if controller.busy:controller.force_close();self.fail('worker timeout')
        return messages

    def test_owned_worker_progress_partial_and_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            settings=replace(Settings(),output=temp,python=sys.executable)
            controller=JobController(settings)
            controller.start('convert',sources=self.sources(),target='csv')
            messages=self.run_job(controller)
            self.assertEqual(controller.state,'SUCCEEDED');self.assertEqual(controller.last_result['completed'],1)
            self.assertTrue(any(m['event']=='progress' for m in messages));self.assertFalse(list((controller.directory/'staging').glob('*.json')))
            self.assertTrue(Path(controller.last_result['files'][0]['output_path']).is_file())
            other=JobController(settings);other.start('convert',sources=self.sources(),target='sif');self.run_job(other)
            self.assertEqual(other.last_result['status'],'failed');self.assertEqual(other.last_result['files'][0]['status'],'failed')

    def test_cancel_and_invalid_target(self):
        with tempfile.TemporaryDirectory() as temp:
            settings=replace(Settings(),output=temp,python=sys.executable)
            c=JobController(settings)
            with self.assertRaises(ValueError):c.start('convert',sources=self.sources(),target='../csv')
            c.start('convert',sources=self.sources()*8,target='xlsx');c.cancel();self.run_job(c)
            self.assertEqual(c.state,'CANCELLED');self.assertIsNone(c.tree)

    def test_output_dirs_land_per_source_and_manifest_private(self):
        store=BrowserStore()
        info=store.call('import',dict(name='per.csv',data=base64.b64encode(b'wave,y\n400,-2\n401,3\n').decode()),{})
        store.call('select',dict(document=info['document'],options={}),{})
        sources=store.conversion_snapshot([info['document']])
        with tempfile.TemporaryDirectory() as temp:
            settings=replace(Settings(),output=temp,python=sys.executable)
            controller=JobController(settings)
            controller.start('convert',sources=sources,target='csv',documents=[info['document']],output_dirs={info['document']:str(Path(temp)/'sources')})
            self.run_job(controller)
            self.assertEqual(controller.state,'SUCCEEDED')
            out=Path(temp)/'sources'
            self.assertTrue((out/'01-per.csv').is_file())
            self.assertEqual(Path(controller.last_result['files'][0]['output_path']).parent,out)
            self.assertTrue((controller.directory/'result'/'manifest.json').is_file())

    def test_output_dir_merge_and_validation(self):
        store=BrowserStore()
        info=store.call('import',dict(name='m1.csv',data=base64.b64encode(b'wave,y\n400,-2\n401,3\n').decode()),{})
        info2=store.call('import',dict(name='m2.csv',data=base64.b64encode(b'wave,c\n400,5\n401,6\n').decode()),{})
        store.call('select',dict(document=info['document'],options={}),{})
        store.call('select',dict(document=info2['document'],options={}),{})
        sources=store.conversion_snapshot([info['document'],info2['document']])
        with tempfile.TemporaryDirectory() as temp:
            settings=replace(Settings(),output=temp,python=sys.executable)
            controller=JobController(settings)
            controller.start('convert',sources=sources,target='csv',merge=True,documents=[info['document'],info2['document']],output_dir=str(Path(temp)/'merged'))
            self.run_job(controller)
            self.assertEqual(controller.state,'SUCCEEDED')
            self.assertTrue(list((Path(temp)/'merged').glob('*-merged.csv')))
            self.assertEqual(Path(controller.last_result['output_dir']).resolve(),(Path(temp)/'merged').resolve())
            bad=JobController(settings)
            with self.assertRaises(ValueError):bad.start('convert',sources=sources,target='csv',documents=[info['document']],output_dirs={info['document']:'relative'})
            with self.assertRaises(ValueError):bad.start('convert',sources=sources,target='csv',documents=[info['document']],output_dirs={'zz'*32:str(Path(temp)/'x')})
            with self.assertRaises(ValueError):bad.start('convert',sources=sources,target='csv',merge=True,documents=[info['document']],output_dirs={info['document']:str(Path(temp)/'x')})

if __name__=='__main__':unittest.main()
