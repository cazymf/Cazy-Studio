import ast
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from PIL import Image, ImageDraw
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
import engine
source=ROOT/'source'/'quality_engine.py'
tree=ast.parse(source.read_text(encoding='utf-8'))
names={'visual_fx_validate','visual_fx_graph','visual_fx_profile','ultra_encode_args','ultra_clip_graph','ultra_segment_command'}
nodes=[n for n in tree.body if (isinstance(n,ast.FunctionDef) and n.name in names) or
    (isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in ('VISUAL_FX_NAMES','VISUAL_FX_PROFILES') for t in n.targets))]
ns=dict(math=math,Path=Path,shutil=shutil,engine=engine)
exec(compile(ast.Module(body=nodes,type_ignores=[]),str(source),'exec'),ns)
FF=shutil.which('ffmpeg')

class UltraTests(unittest.TestCase):
    def test_profiles_and_template(self):
        for name,rate in engine.TIKTOK_BITRATES.items():
            p=engine.Project(width=1080,height=1920,fps=60,render_quality=name)
            q=engine.Project()
            engine.template_apply(q,name,engine.template_capture(p))
            self.assertEqual(q.render_quality,name)
            for hw in (False,True):
                args=ns['ultra_encode_args'](q,hw)
                self.assertEqual(args[args.index('-b:v')+1],f'{rate}M')
                self.assertEqual(args[args.index('-bf')+1],'3')
                self.assertEqual(args[args.index('-colorspace')+1],'bt709')
        for name in ('Natural Clean','TikTok Ultra','Anime Ultra','Maximum Detail'):
            self.assertTrue(ns['visual_fx_profile'](name))

    @unittest.skipUnless(FF,'requires FFmpeg')
    def test_lossless_composition_and_final_encode(self):
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d)
            inp=folder/'source.png'
            Image.new('RGB',(320,180),(180,45,20)).save(inp)
            p=engine.Project(width=1080,height=1920,fps=60,canvas_mode='blur',canvas_brightness=100,
                             canvas_blur=30,render_quality='TikTok Optimized')
            c=engine.Clip(str(inp),'image',end=.1,caption='Hello',caption_y=.15,caption_scale=1.5)
            p.clips=[c]
            def render(name,stack):
                p._cazy_visual_fx=stack
                out=folder/(name+'.mkv')
                cmd=ns['ultra_segment_command'](FF,p,c,engine.probe(c.path),folder,out,6,0)
                subprocess.run(cmd,check=True,capture_output=True,cwd=folder,timeout=90)
                png=folder/(name+'.png')
                subprocess.run([FF,'-loglevel','error','-y','-i',str(out),'-frames:v','1',str(png)],check=True)
                return out,Image.open(png).convert('RGB')
            base,a=render('base',[])
            altered,b=render('fx',[{'name':'RGB Color Curves','amount':100,'red':-100,'green':100,'blue':0}])
            self.assertEqual(a.size,(1080,1920))
            self.assertEqual(a.crop((0,0,1080,450)).tobytes(),b.crop((0,0,1080,450)).tobytes())
            self.assertNotEqual(a.getpixel((540,960)),b.getpixel((540,960)))
            out=folder/'final.mp4'
            subprocess.run([FF,'-loglevel','error','-y','-i',str(altered),*ns['ultra_encode_args'](p,False),str(out)],check=True,timeout=90)
            self.assertGreater(out.stat().st_size,512)
            self.assertEqual(engine.probe(str(out)).fps,60)

if __name__=='__main__':unittest.main()
