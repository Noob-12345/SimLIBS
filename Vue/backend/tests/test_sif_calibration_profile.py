"""Regression tests for Andor SIF nm calibration.

The synthetic fixtures below mirror the header sequence accepted by
``simlibs_ui.spectrum_sif.decode``. The real vendor sample is read only
when its SHA-256 matches the value supplied by Plan; otherwise the real
sample cases are skipped. No business code is changed by this file.
"""
import hashlib
import os
import struct
import unittest
from pathlib import Path

import numpy as np

from simlibs_ui.spectrum_sif import decode as decode_sif

REAL_SIF = Path(os.environ.get('SIMLIBS_REAL_SIF', r'D:/LIBS/CF-LIBS/Andor/1.sif'))
REAL_SHA256 = 'ab0f2e1c0ee83471f89bb1699e3d4f26552ba636710269a93cc37c9fcfb0bf7a'

# Vendor ATSIFIO64.dll evidence for the real sample: single-track profile,
# axis units nm, strictly increasing 1..28752 mapping with the four header
# coefficients (low to high). Offsets are 1-based pixels.
VENDOR_NM_AT_PIXEL = {
    1: 204.58522033691406,
    12845: 394.52337646484375,
    12918: 396.33795166015625,
    28752: 1031.8736572265625,
}
VENDOR_MAX_ABS_DIFF_NM = 6e-5

PROVEN_CAL = [
    204.579399486834,
    0.00581954606318846,
    6.17259654304684e-07,
    6.29804984553154e-12,
]


def _sif(*, version=65567, frames=1, width=100, height=1,
         spectrograph=b'8 Mechelle999 999',
         calibration=b'204.579399486834 0.00581954606318846 6.17259654304684e-07 6.29804984553154e-12',
         axis_name=b'Wavelength', data_type=b'Counts', image_axis=b'Pixel number',
         detector=b'Test Detector', rois=None, values=None, user=b''):
    """Build a minimal Andor SIF accepted by the current decoder.

    ``rois`` entries are (x0, y1, x1, y0, ybin, xbin), matching the wire
    order the decoder reads. ``values`` is a flat list of float32 samples
    laid out frame-major, ROI-major, track-major.
    """
    if rois is None:
        rois = [(1, 1, width, 1, 1, 1)]
    per_frame = sum((r[2] - r[0] + 1) // r[5] * (r[1] - r[3] + 1) // r[4] for r in rois)
    if values is None:
        values = [float(i % 1000) for i in range(per_frame * frames)]
    out = bytearray()
    out += b'Andor Technology Multi-Channel File\n'
    out += b'65538 1\n'
    out += (b'%d 0 0 0 1797483729 -25 \x00 \x00 \x01 \x02 \x01 0 2e-05 1.13303 1.13303 '
            b'10 \x00 11.3303 1e-06 28752 1 0 0 0 1e-08 0 0 \x00 \x00 0 0 5 0 0 0 0 0 '
            b'1 1 99206.4 0 6.5e-06 0 2 6489 1 1 -999 0 0 0 0 0 5 4 30 30034 0 0 1 '
            b'0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 13\n' % version)
    out += detector + b'\n'
    out += b'%d %d\n' % (width, height)
    name = b'test.sif'
    out += str(len(name)).encode() + b' ' + name + b' '
    out += b'\x00\x00'
    out += b'0 '
    out += str(len(user)).encode() + b' ' + user + b' '
    out += b'0 '
    out += b'\x00' * 8
    out += b'0 '
    out += b'0 '
    for _ in range(8):
        out += b'line\n'
    out += spectrograph + b'\n'
    out += b'line\n'
    for _ in range(8):
        out += b'1\n'
    for _ in range(8):
        out += b'line\n'
    out += b'65540\n'
    out += b'\n'
    out += calibration + b'\n'
    out += b'0 1 0 0\n'
    out += b'\n'
    out += b'raman\n'
    for _ in range(3):
        out += b'\n'
    out += str(len(axis_name)).encode() + b' ' + axis_name + b' '
    out += str(len(data_type)).encode() + b' ' + data_type + b' '
    out += str(len(image_axis)).encode() + b' ' + image_axis + b' '
    for _ in range(5):
        out += b'0 '
    out += b'%d %d %d %d\n' % (frames, len(rois), frames * per_frame, per_frame)
    for r in rois:
        out += b'0 '
        out += b'%d %d %d %d %d %d\n' % r
    out += b'\n'
    for f in range(frames):
        out += b'%d\n' % (1000 + f)
    out += b'0\n'
    out += b''.join(struct.pack('<f', v) for v in values)
    return bytes(out)

class SifCalibrationProfileTests(unittest.TestCase):
    def test_proven_single_track_profile_is_calibrated_to_nm(self):
        doc = decode_sif(_sif())
        frame = doc['frames'][0]
        self.assertEqual(len(frame['x']), 100)
        self.assertEqual(frame['unit'], 'nm')
        self.assertTrue(frame['metadata']['calibration_applied'])
        self.assertEqual(frame['metadata']['calibration'], PROVEN_CAL)
        self.assertEqual(frame['metadata']['original_axis'], 'Wavelength')
        self.assertNotIn('No proven nm calibration', frame['metadata']['calibration_note'])
        x = np.asarray(frame['x'], dtype=float)
        self.assertTrue(np.all(np.diff(x) > 0))
        expected = np.polynomial.polynomial.polyval(
            np.arange(1, 101, dtype=float), PROVEN_CAL)
        np.testing.assert_allclose(x, expected, rtol=1e-12, atol=1e-9)

    def test_multi_frame_mechelle_single_track_profile_is_calibrated_to_nm(self):
        doc = decode_sif(_sif(frames=10))
        self.assertEqual(len(doc['frames']), 10)
        expected = np.polynomial.polynomial.polyval(
            np.arange(1, 101, dtype=float), PROVEN_CAL)
        for frame in doc['frames']:
            self.assertEqual(frame['unit'], 'nm')
            self.assertTrue(frame['metadata']['calibration_applied'])
            self.assertEqual(frame['metadata']['calibration'], PROVEN_CAL)
            x = np.asarray(frame['x'], dtype=float)
            np.testing.assert_allclose(x, expected, rtol=1e-12, atol=1e-9)

    def test_regular_spectrograph_non_one_start_and_bin_centres(self):
        rois = [(10, 1, 13, 1, 1, 2)]
        doc = decode_sif(_sif(width=4, height=1, rois=rois,
                              spectrograph=b'0 SR303i'))
        frame = doc['frames'][0]
        self.assertEqual(frame['unit'], 'nm')
        self.assertTrue(frame['metadata']['calibration_applied'])
        self.assertEqual(len(frame['x']), 2)
        self.assertAlmostEqual(frame['x'][0], float(np.polynomial.polynomial.polyval(10.5, PROVEN_CAL)), places=7)
        self.assertAlmostEqual(frame['x'][1], float(np.polynomial.polynomial.polyval(12.5, PROVEN_CAL)), places=7)
        self.assertEqual(frame['metadata']['region']['x0'], 10)

    def test_mechelle_non_one_start_roi_stays_pixel(self):
        rois = [(10, 1, 13, 1, 1, 2)]
        doc = decode_sif(_sif(width=4, height=1, rois=rois))
        frame = doc['frames'][0]
        self.assertEqual(frame['unit'], 'pixel')
        self.assertFalse(frame['metadata']['calibration_applied'])
        self.assertEqual(frame['x'][0], 10.5)
        self.assertEqual(frame['x'][1], 12.5)

    def test_multi_frame_default_calibration_applies_per_frame(self):
        doc = decode_sif(_sif(frames=2, spectrograph=b'0 SR303i'))
        self.assertEqual(len(doc['frames']), 2)
        for frame in doc['frames']:
            self.assertEqual(frame['unit'], 'nm')
            self.assertTrue(frame['metadata']['calibration_applied'])
            x = np.asarray(frame['x'], dtype=float)
            expected = np.polynomial.polynomial.polyval(
                np.arange(1, 101, dtype=float), PROVEN_CAL)
            np.testing.assert_allclose(x, expected, rtol=1e-12, atol=1e-9)
        self.assertEqual(doc['frames'][0]['metadata']['timestamp'], 1000)
        self.assertEqual(doc['frames'][1]['metadata']['timestamp'], 1001)

    def test_per_frame_user_calibration_on_regular_spectrograph_applies_nm(self):
        user = (b'Calibration data for frame 1: 204.579399486834 0.00581954606318846 '
                b'6.17259654304684e-07 6.29804984553154e-12\n'
                b'Calibration data for frame 2: 204.579399486834 0.00581954606318846 '
                b'6.17259654304684e-07 6.29804984553154e-12\n')
        doc = decode_sif(_sif(frames=2, spectrograph=b'0 SR303i', user=user))
        self.assertEqual(len(doc['frames']), 2)
        for frame in doc['frames']:
            self.assertEqual(frame['unit'], 'nm')
            self.assertTrue(frame['metadata']['calibration_applied'])
            x = np.asarray(frame['x'], dtype=float)
            expected = np.polynomial.polynomial.polyval(
                np.arange(1, 101, dtype=float), PROVEN_CAL)
            np.testing.assert_allclose(x, expected, rtol=1e-12, atol=1e-9)
    def test_missing_calibration_keeps_pixel_axis(self):
        doc = decode_sif(_sif(calibration=b''))
        frame = doc['frames'][0]
        self.assertEqual(frame['unit'], 'pixel')
        self.assertFalse(frame['metadata']['calibration_applied'])
        self.assertEqual(frame['metadata']['calibration'], None)
        self.assertEqual(frame['x'][0], 1.0)
        self.assertEqual(frame['x'][-1], 100.0)

    def test_wrong_unit_is_not_treated_as_nm(self):
        doc = decode_sif(_sif(axis_name=b'Counts'))
        frame = doc['frames'][0]
        self.assertEqual(frame['unit'], 'pixel')
        self.assertFalse(frame['metadata']['calibration_applied'])
        self.assertEqual(frame['metadata']['original_axis'], 'Counts')

    def test_two_dimensional_mechelle_is_not_calibrated(self):
        rois = [(1, 2, 100, 1, 1, 1)]
        doc = decode_sif(_sif(height=2, rois=rois))
        self.assertEqual(len(doc['frames']), 2)
        for frame in doc['frames']:
            self.assertEqual(frame['unit'], 'pixel')
            self.assertFalse(frame['metadata']['calibration_applied'])
            self.assertEqual(frame['metadata']['calibration'], None)

    def test_per_frame_user_calibration_on_2d_mechelle_is_not_nm(self):
        user = (b'Calibration data for frame 1: 204.579399486834 0.00581954606318846 '
                b'6.17259654304684e-07 6.29804984553154e-12\n'
                b'Calibration data for frame 2: 204.579399486834 0.00581954606318846 '
                b'6.17259654304684e-07 6.29804984553154e-12\n')
        rois = [(1, 2, 100, 1, 1, 1)]
        doc = decode_sif(_sif(height=2, rois=rois, frames=2, user=user))
        self.assertEqual(len(doc['frames']), 4)
        for frame in doc['frames']:
            self.assertEqual(frame['unit'], 'pixel')
            self.assertFalse(frame['metadata']['calibration_applied'])

    def test_mechelle_2d_detector_first_row_is_not_proven(self):
        # A 2D detector that happens to expose only the first row in its ROI
        # must not be mistaken for the proven single-track profile.
        rois = [(1, 1, 100, 1, 1, 1)]
        doc = decode_sif(_sif(height=2, rois=rois))
        frame = doc['frames'][0]
        self.assertEqual(frame['unit'], 'pixel')
        self.assertFalse(frame['metadata']['calibration_applied'])
        self.assertEqual(frame['metadata']['calibration'], None)

    def test_mechelle_proven_layout_rejects_non_four_coefficients(self):
        doc = decode_sif(_sif(calibration=b'204.579399486834 0.00581954606318846 6.17259654304684e-07'))
        frame = doc['frames'][0]
        self.assertEqual(frame['unit'], 'pixel')
        self.assertFalse(frame['metadata']['calibration_applied'])

    def test_mechelle_proven_layout_rejects_identity_coefficients(self):
        doc = decode_sif(_sif(calibration=b'0 1 0 0'))
        frame = doc['frames'][0]
        self.assertEqual(frame['unit'], 'pixel')
        self.assertFalse(frame['metadata']['calibration_applied'])

    def test_mechelle_proven_layout_rejects_non_increasing_coefficients(self):
        doc = decode_sif(_sif(calibration=b'300 -1 0 0'))
        frame = doc['frames'][0]
        self.assertEqual(frame['unit'], 'pixel')
        self.assertFalse(frame['metadata']['calibration_applied'])

    def test_mechelle_proven_layout_rejects_non_nm_axis(self):
        doc = decode_sif(_sif(axis_name=b'Counts'))
        frame = doc['frames'][0]
        self.assertEqual(frame['unit'], 'pixel')
        self.assertFalse(frame['metadata']['calibration_applied'])

    def test_regular_identity_calibration_is_rejected_but_candidate_kept(self):
        doc = decode_sif(_sif(spectrograph=b'0 SR303i', calibration=b'0 1 0 0'))
        frame = doc['frames'][0]
        self.assertEqual(frame['unit'], 'pixel')
        self.assertFalse(frame['metadata']['calibration_applied'])
        self.assertEqual(frame['metadata']['calibration'], [0.0, 1.0, 0.0, 0.0])

    def test_intensity_values_are_preserved(self):
        values = [float(i) for i in range(100)]
        doc = decode_sif(_sif(values=values))
        frame = doc['frames'][0]
        self.assertEqual(frame['curves']['counts'][0], 0.0)
        self.assertEqual(frame['curves']['counts'][-1], 99.0)
        self.assertEqual(max(frame['curves']['counts']), 99.0)

    @unittest.skipUnless(REAL_SIF.is_file() and
                         hashlib.sha256(REAL_SIF.read_bytes()).hexdigest() == REAL_SHA256,
                         'vendor sample or SHA-256 not available')
    def test_real_vendor_sample_matches_vendor_evidence(self):
        from simlibs_ui.spectrum_browser import BrowserStore
        from simlibs_ui.settings import Settings
        store = BrowserStore()
        payload = REAL_SIF.read_bytes()
        result = store.ingest_bytes('1.sif', payload)
        measurement = result['measurement']
        self.assertEqual(measurement['unit'], 'nm')
        x = np.asarray(measurement['xs'], dtype=float)
        self.assertEqual(len(x), 28752)
        frame = result['info']['frames'][0]
        self.assertEqual(frame['metadata']['region']['width'], 28752)
        self.assertEqual(frame['metadata']['region']['height'], 1)
        self.assertTrue(frame['metadata']['calibration_applied'])
        self.assertEqual(frame['metadata']['calibration'], PROVEN_CAL)
        self.assertEqual(frame['metadata']['original_axis'], 'Wavelength')
        expected = np.polynomial.polynomial.polyval(
            np.arange(1, 28753, dtype=float), PROVEN_CAL)
        self.assertLessEqual(float(np.max(np.abs(x - expected))), VENDOR_MAX_ABS_DIFF_NM)
        for pixel, value in VENDOR_NM_AT_PIXEL.items():
            self.assertLessEqual(abs(x[pixel - 1] - value), VENDOR_MAX_ABS_DIFF_NM)
        # Peak analysis through the real BrowserStore import/select/process path.
        proc = store.call('process', dict(document=result['info']['document'],
                                          curve='counts',
                                          parameters=dict(mode='peaks')),
                          {'line_database': Settings().line_database})
        peaks = proc['peaks']
        indices = [p['index'] for p in peaks]
        self.assertIn(12844, indices)
        self.assertIn(12917, indices)
        peak_x = {p['index']: p['x'] for p in peaks}
        self.assertLessEqual(abs(peak_x[12844] - 394.5233844), 1e-5)
        self.assertLessEqual(abs(peak_x[12917] - 396.3379585), 1e-5)
        # Library queries are driven by the result unit and the peak x values.
        settings = {'line_database': Settings().line_database}
        for index in (12844, 12917):
            peak = peak_x[index]
            wide = store.call('peak-identify', dict(source='local',
                                                    wavelength_nm=peak,
                                                    tolerance_nm=0.2), settings)
            labels = {c['element'] + ' ' + c['species'] for c in wide['candidates']}
            self.assertIn('Al I', labels, f'0.2 nm match missing for {peak}')
            narrow = store.call('peak-identify', dict(source='local',
                                                     wavelength_nm=peak,
                                                     tolerance_nm=0.1), settings)
            narrow_labels = {c['element'] + ' ' + c['species'] for c in narrow['candidates']}
            self.assertNotIn('Al I', narrow_labels, f'0.1 nm should not match Al I for {peak}')


if __name__ == '__main__':
    unittest.main()
