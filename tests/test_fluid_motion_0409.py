import ast
import math
import re
import tempfile
import shutil
import subprocess
import unittest
from pathlib import Path

path=Path(__file__).resolve().parents[1]/'source'/'quality_engine.py'
tree=ast.parse(path.read_text(encoding='utf-8'))
nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ('fluid_motion_filters','fluid_gpu_sampling','fluid_scene_blend_guard','fluid_detect_cuts')]
ns={'math':math,'re':re,'Path':Path,'_creative_run':lambda cmd,**kw:subprocess.run(cmd,check=True,capture_output=True,cwd=kw.get('cwd'))}
exec(compile(ast.Module(body=nodes,type_ignores=[]),str(path),'exec'),ns)
filters=ns['fluid_motion_filters']

class FluidMotion(unittest.TestCase):
    def test_gpu_sampling(self):
        sample=ns['fluid_gpu_sampling']
        self.assertEqual(sample(120,60,'Fast'),(60,120))
        self.assertEqual(sample(120,60,'Balanced'),(120,240))
        self.assertEqual(sample(240,60,'Maximum'),(240,480))
        self.assertEqual(sample(30,60,'Balanced'),(30,60))
        with self.assertRaises(ValueError):sample(30,120,'Balanced')
    def test_guard(self):
        result=ns['fluid_scene_blend_guard'](filters(240,60,360),[.5],240)
        self.assertIn(":enable='not(between(t,",result[0])
        self.assertEqual(result[-1],'fps=60')
    @unittest.skipUnless(shutil.which('ffmpeg'),'requires FFmpeg')
    def test_scene_cut_detection_and_guard(self):
        ff=shutil.which('ffmpeg')
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'cut.mp4'
            subprocess.run([ff,'-hide_banner','-loglevel','error','-f','lavfi','-i','color=black:s=160x96:r=120:d=0.5','-f','lavfi','-i','color=white:s=160x96:r=120:d=0.5','-filter_complex','[0:v][1:v]concat=n=2:v=1:a=0','-c:v','libx264',str(p)],check=True)
            cuts=ns['fluid_detect_cuts'](ff,str(p),0,1,d,None)
            self.assertTrue(any(abs(x-.5)<.04 for x in cuts))
            guarded=ns['fluid_scene_blend_guard'](filters(120,60,360),cuts,120)
            raw=subprocess.check_output([ff,'-hide_banner','-loglevel','error','-i',str(p),'-vf',','.join(guarded)+',format=gray','-f','rawvideo','-'])
            size=160*96
            frames=[raw[i] for i in range(0,len(raw),size)]
            self.assertTrue(all(v<20 or v>235 for v in frames))
    def test_native_shutter(self):
        self.assertEqual(filters(120,60,180),['fps=60'])
        self.assertEqual(filters(120,60,360),["tmix=frames=2:weights='1 1'",'fps=60'])
        self.assertEqual(filters(240,60,270),["tmix=frames=3:weights='1 1 1'",'fps=60'])
        self.assertEqual(filters(120,60,270),["tmix=frames=2:weights='0.5 1'",'fps=60'])
    def test_optical_flow(self):
        result=filters(120,60,180,True)
        self.assertIn('scd=fdiff',result[0])
        self.assertTrue(result[1].startswith('tmix='))
        self.assertEqual(result[-1],'fps=60')
    def test_invalid(self):
        with self.assertRaises(ValueError): filters(30,60,180)
    @unittest.skipUnless(shutil.which('ffmpeg'),'requires FFmpeg')
    def test_real_media(self):
        for vectors in (False,True):
            cmd=['ffmpeg','-hide_banner','-loglevel','error','-f','lavfi','-i',
                 'testsrc2=size=160x96:rate=120:duration=1',
                 '-vf',','.join(filters(120,60,360,vectors)),
                 '-f','null','-']
            subprocess.run(cmd,check=True,capture_output=True)

if __name__=='__main__': unittest.main()
