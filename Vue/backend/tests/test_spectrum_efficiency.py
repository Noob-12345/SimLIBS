import io
import json
import unittest
import zipfile
import numpy as np
from simlibs_ui.spectrum_efficiency import parse_efficiency_bytes, correct_intensity

def xlsx_bytes(rows):
    body=''.join('<row r="%d">%s</row>'%(i+1,''.join('<c r="%s%d" t="inlineStr"><is><t>%s</t></is></c>'%(chr(65+j),i+1,v) for j,v in enumerate(row))) for i,row in enumerate(rows))
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w') as z:
        z.writestr('xl/workbook.xml','<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Efficiency" r:id="r1"/></sheets></workbook>')
        z.writestr('xl/_rels/workbook.xml.rels','<Relationships><Relationship Id="r1" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr('xl/worksheets/sheet1.xml','<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'+body+'</sheetData></worksheet>')
    return out.getvalue()

class EfficiencyTests(unittest.TestCase):
    def test_csv_sort_interpolate_extend_and_negative(self):
        curve=parse_efficiency_bytes(b'# comment\nlambda,efficiency\n500,.5\n400,.25\n','cal.csv')
        self.assertEqual(curve.wavelength.tolist(),[400,500]); corrected,diag=correct_intensity([300,450,600],[-2,10,-4],curve)
        np.testing.assert_allclose(corrected,[-8,10/.375,-8]);self.assertEqual(diag['points'],2);self.assertEqual(diag['efficiency_min'],.25)
    def test_xlsx_and_column_detection(self):
        curve=parse_efficiency_bytes(xlsx_bytes([['wavelength','eta'],['400','0.2'],['500','0.8']]),'cal.xlsx')
        self.assertEqual(curve.source_format,'XLSX');self.assertEqual(curve.wavelength_column,'wavelength');self.assertEqual(curve.efficiency_column,'eta')
    def test_invalid_efficiency_and_points(self):
        for raw in (b'wavelength,efficiency\n400,0\n500,.5',b'wavelength,efficiency\n400,-1\n500,.5',b'wavelength,efficiency\n400,NaN\n500,.5'):
            with self.assertRaisesRegex(ValueError,'效率') : parse_efficiency_bytes(raw,'bad.csv')
        with self.assertRaisesRegex(ValueError,'至少需要2'):parse_efficiency_bytes(b'wavelength,efficiency\n400,.5','one.csv')
    def test_unsorted_duplicate_wavelength_rejected(self):
        with self.assertRaisesRegex(ValueError,'不能重复'):parse_efficiency_bytes(b'wavelength,efficiency\n400,.5\n400,.6','dup.csv')

if __name__=='__main__':unittest.main()
