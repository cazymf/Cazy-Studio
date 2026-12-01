import os
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from PIL import Image,ImageDraw
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
import engine

class CanvasTests(unittest.TestCase):
    def test_project_roundtrip(self):
        p=engine.Project(canvas_mode='blur',canvas_blur=66)
        c=engine.Clip('x','image',foreground_scale=2,foreground_x=.4,foreground_y=.6)
        p.clips=[c]
        q=engine.Project.from_json(p.to_json())
        self.assertEqual(q.canvas_mode,'blur')
        self.assertEqual(q.canvas_blur,66)
        self.assertEqual(q.clips[0].foreground_scale,2)
        self.assertEqual(q.clips[0].foreground_y,.6)
        self.assertEqual(engine.Project.from_json('{"format":"cazy-studio","version":1}').canvas_mode,'black')

    def test_preview(self):
        source=Image.new('RGB',(640,360),(180,45,20))
        ImageDraw.Draw(source).rectangle((260,120,380,240),fill=(20,200,60))
        c=engine.Clip('x','image')
        for w,h in ((1080,1920),(1440,2560),(1920,1080)):
            p=engine.Project(width=w,height=h,canvas_mode='blur')
            c.foreground_scale=1.65
            frame,rect=engine.canvas_preview(source,w,h,c,p)
            self.assertEqual(frame.size,(w,h))
            self.assertEqual(rect,engine.canvas_geometry(640,360,w,h,c))
            self.assertGreater(max(frame.getpixel((10,10))),35)
            self.assertGreater(frame.getpixel((w//2,h//2))[1],150)
            c.foreground_scale=.75
            _,smaller=engine.canvas_preview(source,w,h,c,p)
            self.assertLess(smaller[0],rect[0])

    @unittest.skipIf(os.name=='nt','FFmpeg export verified on Linux')
    def test_export(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            source=Image.new('RGB',(640,360),(180,45,20))
            ImageDraw.Draw(source).rectangle((260,120,380,240),fill=(20,200,60))
            source.save(p/'input.png')
            c=engine.Clip(str(p/'input.png'),'image',end=.25,foreground_scale=1.65)
            q=engine.Project(clips=[c],width=1080,height=1920,canvas_mode='blur')
            engine.render(q,str(p/'out.mp4'))
            subprocess.run([engine.get_ffmpeg(),'-loglevel','error','-y','-i',str(p/'out.mp4'),'-frames:v','1',str(p/'frame.png')],check=True)
            with Image.open(p/'frame.png') as im:
                self.assertEqual(im.size,(1080,1920))
                self.assertGreater(max(im.getpixel((10,10))),35)
                self.assertGreater(im.getpixel((540,960))[1],150)

if __name__=='__main__':unittest.main()
