"""Offline unit/integration tests; temporary synthetic media only, no network."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import numpy as np
import shot_detector as detector
import make_shot_gifs as gifs
import build_shotlist_html as html


def scene(seed):
    rng = np.random.default_rng(seed)
    # Broad, static blocks; realistic spatial signal rather than full-frame flash.
    return np.repeat(np.repeat(rng.integers(40, 230, (8, 6, 3), dtype=np.uint8), 16, 0), 12, 1)


def repeat(frame, n):
    return np.repeat(frame[None], n, axis=0)


class DetectorTests(unittest.TestCase):
    def events(self, frames):
        return detector.detect_features(np.arange(len(frames))/30, frames)

    def test_subtle_cut_features(self):
        a = scene(1)
        b = np.clip(a.astype(float)+22, 0, 255).astype(np.uint8)
        frames = np.concatenate([repeat(a, 30), repeat(b, 30)])
        ev = self.events(frames)
        self.assertEqual([(e['kind'], e['time']) for e in ev], [('subtle_cut', 1.)])

    def test_fade_black_one_boundary(self):
        a, b = scene(1), scene(2)
        frames = np.concatenate([repeat(a, 30),
                                 np.array([a*x for x in np.linspace(1, 0, 7)]).astype(np.uint8),
                                 np.array([b*x for x in np.linspace(0, 1, 7)]).astype(np.uint8),
                                 repeat(b, 30)])
        ev = [e for e in self.events(frames) if e['kind'] == 'fade_black']
        self.assertEqual(len(ev), 1)
        self.assertAlmostEqual(ev[0]['time'], 36/30, places=3)

    def test_dissolve_one_boundary(self):
        a, b = scene(1), scene(2)
        blend = np.array([a.astype(float)*(1-x)+b*x for x in np.linspace(0, 1, 13)]).astype(np.uint8)
        frames = np.concatenate([repeat(a, 30), blend, repeat(b, 30)])
        ev = [e for e in self.events(frames) if e['kind'] == 'dissolve']
        self.assertEqual(len(ev), 1)
        self.assertLess(abs(ev[0]['time']-36/30), .15)

    def test_title_not_a_cut(self):
        frames = repeat(scene(1), 90)
        frames[30:60, :20] = 255
        self.assertEqual(self.events(frames), [])

    def test_internal_motion_not_a_cut(self):
        frames = repeat(np.full((128, 72, 3), 140, np.uint8), 90)
        for i in range(90):
            x=i%45
            frames[i, 45:70, x:x+12] = 50
        self.assertEqual(self.events(frames), [])

    def test_black_flash_not_a_fade(self):
        frames = repeat(scene(1), 90)
        frames[45] = 0
        self.assertFalse(any(e['kind'] == 'fade_black' for e in self.events(frames)))

    def test_real_short_third_scene_survives(self):
        frames = np.concatenate([repeat(scene(1), 30), repeat(scene(3), 1), repeat(scene(2), 30)])
        with patch.object(detector, 'decode', return_value=(np.arange(len(frames))/30, frames)), \
             patch.object(detector, 'legacy_cuts', return_value=[1., 1.033]):
            cuts, _ = detector.hybrid_cuts('unused', .1, 'ffmpeg', 'ffprobe')
        self.assertIn(1., cuts)
        self.assertIn(1.033, cuts)

    def test_one_frame_blend_collapsed_not_duration_only(self):
        a,b = scene(1),scene(2)
        mid = ((a.astype(float)+b)/2).astype(np.uint8)
        frames = np.concatenate([repeat(a, 30), mid[None], repeat(b, 30)])
        with patch.object(detector, 'decode', return_value=(np.arange(len(frames))/30, frames)), \
             patch.object(detector, 'legacy_cuts', return_value=[1., 1.033]):
            cuts, _ = detector.hybrid_cuts('unused', .1, 'ffmpeg', 'ffprobe')
        self.assertEqual(cuts, [1.])

    def test_consumer_compatibility_and_no_mutation(self):
        old = [{'i':1, 'start':0., 'end':1., 'dur':1.},
               {'i':2, 'start':1., 'end':1.067, 'dur':.067},
               {'i':3, 'start':1.067, 'end':2., 'dur':.933}]
        for func in [gifs.merge_false_cuts, html.merge_false_cuts]:
            self.assertEqual(len(func(old)), 2)
            new = [dict(x, preserve_short=True) for x in old]
            self.assertEqual(func(new), new)
            self.assertEqual(old[0]['end'], 1.)
        self.assertEqual(gifs.merge_false_cuts(old), html.merge_false_cuts(old))

    def test_brightness_dip_same_view_not_a_transition(self):
        a = scene(1)
        frames = np.concatenate([repeat(a,30),
                                 np.array([a*x for x in np.linspace(1,0,9)]).astype(np.uint8),
                                 np.array([a*x for x in np.linspace(0,1,9)]).astype(np.uint8),
                                 repeat(a,30)])
        self.assertEqual(self.events(frames), [])

    def test_pts_not_assumed_cfr(self):
        frames = np.concatenate([repeat(scene(1),30),repeat(scene(2),30)])
        times = np.arange(60)/30
        times[30:] += .7
        ev = detector.detect_features(times,frames)
        self.assertEqual([(e['kind'], e['time']) for e in ev], [('subtle_cut',1.7)])

    def test_cli_refuses_existing_outputs(self):
        import sys
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as tmp:
            out=Path(tmp)/'existing'
            out.mkdir()
            sentinel=out/'intervals.json'
            sentinel.write_text('existing-results')
            p=subprocess.run([sys.executable,str(Path(__file__).with_name('analyze_ref_shots.py')),
                              'not-a-video',str(out),'.1'],capture_output=True,text=True)
            self.assertNotEqual(p.returncode,0)
            self.assertIn('refusing to overwrite',p.stderr)
            self.assertEqual(sentinel.read_text(),'existing-results')

    def test_ffmpeg_failure_is_not_empty_success(self):
        with self.assertRaises(RuntimeError):
            detector.legacy_cuts('does-not-exist.mp4',.1,'ffmpeg')

    def test_invalid_pts_rejected(self):
        with self.assertRaises(ValueError):
            detector.detect_features([0,0], repeat(scene(1),2))

    def test_encoded_subtle_and_gradual_known_boundaries(self):
        a, b = scene(1), scene(2)
        subtle = np.clip(a.astype(float)+[42,-22,0],0,255).astype(np.uint8)
        fade = np.concatenate([repeat(a,30),
                               np.array([a*x for x in np.linspace(1,0,7)]).astype(np.uint8),
                               np.array([b*x for x in np.linspace(0,1,7)]).astype(np.uint8),repeat(b,30)])
        dissolve = np.concatenate([repeat(a,30),
                                   np.array([a.astype(float)*(1-x)+b*x for x in np.linspace(0,1,13)]).astype(np.uint8),
                                   repeat(b,30)])
        for name, frames, expected in [('subtle',np.concatenate([repeat(a,30),repeat(subtle,30)]),1.),
                                        ('fade',fade,1.2),('dissolve',dissolve,1.2)]:
            with self.subTest(name=name), tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as tmp:
                video=Path(tmp)/'synthetic.mp4'
                p=subprocess.run(['ffmpeg','-v','error','-f','rawvideo','-pix_fmt','rgb24',
                                  '-s','72x128','-r','30','-i','-','-an','-c:v','libx264',
                                  '-threads','1','-crf','12','-pix_fmt','yuv420p',str(video)],
                                 input=frames.tobytes(),capture_output=True)
                self.assertEqual(p.returncode,0,p.stderr)
                old=detector.legacy_cuts(video,.1,'ffmpeg')
                cuts,_=detector.hybrid_cuts(video,.1,'ffmpeg','ffprobe')
                self.assertEqual(len(cuts),1,(name,old,cuts))
                self.assertLessEqual(abs(cuts[0]-expected),.15,(name,old,cuts))
                if name=='subtle':
                    self.assertEqual(old,[])

    def test_consumers_real_short_gif_and_html_offline(self):
        self.check_consumers_short(2)

    def test_consumers_one_frame_gif_and_html_offline(self):
        self.check_consumers_short(1)

    def check_consumers_short(self, nframes):
        import json
        from PIL import Image
        frames=np.concatenate([repeat(scene(1),30),repeat(scene(2),nframes),repeat(scene(3),30)])
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as tmp:
            root=Path(tmp)
            video=root/'synthetic.mp4'
            p=subprocess.run(['ffmpeg','-v','error','-f','rawvideo','-pix_fmt','rgb24',
                              '-s','72x128','-r','30','-i','-','-an','-c:v','libx264',
                              '-threads','1',str(video)],input=frames.tobytes(),capture_output=True)
            self.assertEqual(p.returncode,0,p.stderr)
            shots=root/'shots'
            shots.mkdir()
            bounds=[0.,1.,round(1+nframes/30,3),round(2+nframes/30,3)]
            intervals=[dict(i=i+1,start=bounds[i],end=bounds[i+1],
                            dur=round(bounds[i+1]-bounds[i],3),preserve_short=True) for i in range(3)]
            (shots/'intervals.json').write_text(json.dumps({'intervals':intervals}))
            for i in range(1,4):
                Image.fromarray(scene(i)).save(shots/f'f{i:02d}.jpg')
            with patch('sys.argv',['make_shot_gifs.py',str(video),str(shots),str(shots),'72']):
                gifs.main()
            metadata=json.loads((shots/'gifs.json').read_text())
            self.assertEqual(len(metadata),3)
            for row in metadata:
                with Image.open(shots/row['file']) as image:
                    self.assertGreaterEqual(image.n_frames,1)
                    if row['fr'] == 2:
                        error=np.abs(np.asarray(image.convert('RGB')).astype(float)-scene(2)).mean()/255
                        self.assertLess(error,.08, 'short preview must show its own scene, not its neighbor')
            output=root/'test.html'
            with patch('sys.argv',['build_shotlist_html.py',str(shots),str(output),'synthetic']):
                html.main()
            doc=output.read_text()
            self.assertIn('3 tomas',doc)
            self.assertIn('s03.gif',doc)
            self.assertEqual(metadata[1]['fr'],2)
            self.assertEqual(metadata[1]['dur'],round(nframes/30,3))

    def test_encoded_nonzero_pts_origin(self):
        self.check_encoded_pts(False)

    def test_encoded_vfr_nonzero_pts_origin(self):
        self.check_encoded_pts(True)

    def check_encoded_pts(self, vfr):
        frames=np.concatenate([repeat(scene(1),30),repeat(scene(2),30)])
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as tmp:
            video=Path(tmp)/'offset.mp4'
            vf="setpts='if(lt(N,30),N/(30*TB),(N+21)/(30*TB))'" if vfr else 'null'
            p=subprocess.run(['ffmpeg','-v','error','-f','rawvideo','-pix_fmt','rgb24',
                              '-s','72x128','-r','30','-i','-','-vf',vf,'-vsync','vfr',
                              '-c:v','libx264','-threads','1','-crf','12','-output_ts_offset','5',str(video)],
                             input=frames.tobytes(),capture_output=True)
            self.assertEqual(p.returncode,0,p.stderr)
            old=detector.legacy_cuts(video,.1,'ffmpeg')
            new,_=detector.hybrid_cuts(video,.1,'ffmpeg','ffprobe')
            self.assertEqual(old,[1.7 if vfr else 1.])
            self.assertEqual(new,old)
            # Exercise the CLI too: nonzero MP4 origin must not pad a 2s clip to 7s.
            import sys, json
            output=Path(tmp)/'cli'
            p=subprocess.run([sys.executable,str(Path(__file__).with_name('analyze_ref_shots.py')),
                              str(video),str(output),'.1','--detector','hybrid'],capture_output=True,text=True)
            self.assertEqual(p.returncode,0,p.stderr)
            doc=json.loads((output/'intervals.json').read_text())
            self.assertAlmostEqual(doc['duration'],2.7 if vfr else 2.,places=2)
            self.assertEqual(doc['n_intervals'],2)

    def test_ffmpeg_real_encoded_cuts_and_pts(self):
        frames = np.concatenate([repeat(scene(1),30),repeat(scene(2),2),repeat(scene(3),30)])
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as tmp:
            video = Path(tmp)/'synthetic.mp4'
            p = subprocess.run(['ffmpeg','-v','error','-threads','1','-f','rawvideo','-pix_fmt','rgb24',
                                '-s','72x128','-r','30','-i','-','-an','-c:v','libx264','-threads','1',
                                '-crf','12','-pix_fmt','yuv420p',str(video)], input=frames.tobytes(),capture_output=True)
            self.assertEqual(p.returncode,0,p.stderr)
            old = detector.legacy_cuts(video,.1,'ffmpeg')
            new, _ = detector.hybrid_cuts(video,.1,'ffmpeg','ffprobe')
            self.assertEqual(old, [1.,1.067])
            self.assertEqual(new,old)


if __name__ == '__main__':
    unittest.main()
