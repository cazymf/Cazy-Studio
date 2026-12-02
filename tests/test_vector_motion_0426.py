import ast
import math
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
import numpy as np
import cv2
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
import engine
import quality_engine as q
FF=shutil.which('ffmpeg')

class Motion(unittest.TestCase):
    def test_template(self):
        p=engine.Project(vector_motion=engine.VECTOR_MOTION_PRESETS['Anime Ultra'].copy())
        other=engine.Project()
        engine.template_apply(other,'Anime',engine.template_capture(p))
        self.assertEqual(other.vector_motion,p.vector_motion)
        self.assertEqual(engine.Project.from_json(other.to_json()).vector_motion,p.vector_motion)
        self.assertFalse(engine.vector_motion_active(engine.Project()))
        with self.assertRaises(ValueError):engine.vector_motion_validate({'amount':201})

    def test_static_cut_and_motion(self):
        rng=np.random.default_rng(9)
        pattern=rng.integers(0,256,(192,320,3),dtype=np.uint8)
        a=cv2.GaussianBlur(pattern,(5,5),0)
        b=cv2.warpAffine(a,np.float32([[1,0,8],[0,1,0]]),(320,192),borderMode=cv2.BORDER_REFLECT)
        cfg=engine.VECTOR_MOTION_PRESETS['Anime Ultra'].copy()
        cfg.update(max_distance=120,ghost_guard=60,scene_guard=True)
        self.assertTrue(np.array_equal(q.vector_motion_frame(a,a,cfg),a))
        self.assertTrue(np.array_equal(q.vector_motion_frame(None,b,cfg),b))
        out=q.vector_motion_frame(a,b,cfg)
        self.assertEqual(out.shape,b.shape)
        self.assertGreater(np.mean(np.abs(out[40:-40,40:-40].astype(float)-b[40:-40,40:-40])),.5)
        cfg['enabled']=False
        self.assertTrue(np.array_equal(q.vector_motion_frame(a,b,cfg),b))
        cfg['enabled']=True
        white=np.full_like(a,255)
        self.assertTrue(np.array_equal(q.vector_motion_frame(a,white,cfg),white))

    @unittest.skipUnless(FF,'requires FFmpeg')
    def test_trimmed_motion_composition(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);src=folder/'source.mp4'
            subprocess.run([FF,'-loglevel','error','-y','-f','lavfi','-i','testsrc2=s=320x180:r=30:d=2',
                            '-c:v','libx264',str(src)],check=True)
            p=engine.Project(width=320,height=480,fps=30,canvas_mode='blur',
                vector_motion=engine.VECTOR_MOTION_PRESETS['Fast' if 'Fast' in engine.VECTOR_MOTION_PRESETS else 'TikTok Silky'].copy())
            p.vector_motion['quality']='Fast'
            c=engine.Clip(str(src),'video',start=.5,end=.9,caption='TEXT',caption_y=.1)
            p.clips=[c];info=engine.probe(c.path)
            mv=folder/'motion.mkv';out=folder/'composed.mkv'
            q.render_vector_motion_clip(FF,p,c,info,mv,12,threading.Event())
            self.assertAlmostEqual(engine.probe(str(mv)).duration,.4,delta=.05)
            subprocess.run(q.ultra_segment_command(FF,p,c,info,folder,out,12,0,mv),check=True,capture_output=True,cwd=folder,timeout=90)
            self.assertAlmostEqual(engine.probe(str(out)).duration,.4,delta=.05)
            png=folder/'frame.png'
            subprocess.run([FF,'-loglevel','error','-y','-i',str(out),'-frames:v','1',str(png)],check=True)
            im=Image.open(png).convert('RGB')
            self.assertEqual(im.size,(320,480))
            self.assertGreater(max(min(pixel) for pixel in im.crop((50,10,270,90)).getdata()),200)
            self.assertGreater(max(im.getpixel((10,10))),20)

if __name__=='__main__':unittest.main()
