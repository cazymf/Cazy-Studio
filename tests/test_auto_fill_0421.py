import os
import ast
import copy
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

    def test_foreground_mouse_transform(self):
        from types import SimpleNamespace
        tree=ast.parse((ROOT/'source'/'app.py').read_text(encoding='utf-8'))
        studio=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Studio')
        names={'_canvas_handles','_canvas_target','_monitor_press','_monitor_move','_monitor_release'}
        nodes=[n for n in studio.body if isinstance(n,ast.FunctionDef) and n.name in names]
        ns={'engine':engine}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'canvas_methods','exec'),ns)
        class Dummy:pass
        for name in names:setattr(Dummy,name,ns[name])
        a=Dummy()
        c=engine.Clip('x','image')
        a.project=engine.Project(clips=[c],canvas_mode='blur',width=1080,height=1920)
        a.playhead=0;a.exporting=False;a._canvas_edit=True;a._canvas_drag=None
        a._canvas_hit=(c,100,0,270,480,446,250,-88,115)
        saved=[]
        a._snapshot=lambda:saved.append(copy.deepcopy(a.project))
        a._stop_preview_audio=lambda:None
        a._invalidate_monitor_fx=lambda:None
        a._paint_caption_monitor=lambda:None
        a.status_var=SimpleNamespace(set=lambda _:None)
        evt=lambda x,y:SimpleNamespace(x=x,y=y)
        a._monitor_press(evt(235,240))
        a._monitor_move(evt(235,288))
        a._monitor_release(evt(235,288))
        self.assertAlmostEqual(c.foreground_y,.6)
        self.assertEqual(len(saved),1)
        hx,hy=a._canvas_handles(a._canvas_hit)[3]
        a._monitor_press(evt(hx,hy))
        a._monitor_move(evt(hx+30,hy+30))
        a._monitor_release(evt(hx+30,hy+30))
        self.assertGreater(c.foreground_scale,1.65)
        self.assertEqual(len(saved),2)

    def test_caption_priority_and_drag_capture(self):
        from types import SimpleNamespace
        tree=ast.parse((ROOT/'source'/'app.py').read_text(encoding='utf-8'))
        studio=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Studio')
        names={'_canvas_handles','_canvas_target','_monitor_press','_monitor_move','_monitor_release',
               '_caption_under_mouse','_caption_corners','_caption_handle','_caption_press','_caption_move',
               '_caption_release','_caption_sync_size'}
        nodes=[n for n in studio.body if isinstance(n,ast.FunctionDef) and n.name in names]
        ns={'engine':engine}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'layer_methods','exec'),ns)
        class Dummy:pass
        for name in names:setattr(Dummy,name,ns[name])
        a=Dummy()
        c=engine.Clip('x','image',caption='Hello',caption_x=.5,caption_y=.5)
        a.project=engine.Project(clips=[c],canvas_mode='blur',width=1080,height=1920)
        a.playhead=0;a.exporting=False;a._canvas_edit=True;a._monitor_selection='frame'
        a._canvas_drag=a._caption_drag=a._caption_resize=None
        a._canvas_hit=(c,100,0,270,480,446,250,-88,115)
        a._caption_hit=(c,100,0,270,480,105,228,60,24)
        saved=[]
        a._snapshot=lambda:saved.append(copy.deepcopy(a.project))
        a._stop_preview_audio=lambda:None
        a._invalidate_monitor_fx=lambda:None
        a._paint_caption_monitor=lambda:None
        a._caption_hover=lambda event:None
        a.status_var=SimpleNamespace(set=lambda _:None)
        evt=lambda x,y:SimpleNamespace(x=x,y=y)
        a._monitor_press(evt(235,240))
        self.assertEqual(a._monitor_selection,'text')
        self.assertIsNotNone(a._caption_drag)
        self.assertIsNone(a._canvas_drag)
        a._monitor_move(evt(235,384))
        a._monitor_release(evt(235,384))
        self.assertAlmostEqual(c.caption_y,.8)
        self.assertEqual(c.foreground_y,.5)
        self.assertIsNone(a._caption_drag)
        self.assertEqual(len(saved),1)
        # A video-body click switches back to frame, without touching the caption.
        a._caption_hit=(c,100,0,270,480,105,372,60,24)
        a._monitor_press(evt(170,200))
        a._monitor_move(evt(170,248))
        a._monitor_release(evt(170,248))
        self.assertEqual(a._monitor_selection,'frame')
        self.assertAlmostEqual(c.foreground_y,.6)
        self.assertAlmostEqual(c.caption_y,.8)
        self.assertEqual(len(saved),2)
        # Select caption, then drag its corner to resize, not the video.
        a._monitor_press(evt(235,384))
        a._monitor_release(evt(235,384))
        hx,hy=a._caption_corners(a._caption_hit)[3]
        a._monitor_press(evt(hx,hy))
        self.assertIsNotNone(a._caption_resize)
        a._monitor_move(evt(hx+25,hy+12))
        a._monitor_release(evt(hx+25,hy+12))
        self.assertGreater(c.caption_scale,1.)
        self.assertEqual(c.foreground_scale,1.65)
        self.assertEqual(len(saved),3)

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
