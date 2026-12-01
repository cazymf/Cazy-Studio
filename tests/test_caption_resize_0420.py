import ast
import copy
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from PIL import Image,ImageDraw,ImageTk
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
import engine

class CaptionResize(unittest.TestCase):
    def test_old_and_new_projects(self):
        p=engine.Project.from_json('{"format":"cazy-studio","version":1,"clips":[{"path":"x","kind":"image","caption":"hello"}]}')
        self.assertEqual(p.clips[0].caption_scale,1.)
        p.clips[0].caption_scale=1.75
        self.assertEqual(engine.Project.from_json(p.to_json()).clips[0].caption_scale,1.75)
        self.assertEqual(engine.caption_scale_value(0),.25)
        self.assertEqual(engine.caption_scale_value(100),4.)
        self.assertEqual(engine.caption_scale_value(float('nan')),1.)

    def test_scaled_bitmap(self):
        for w,h in ((1280,720),(1080,1920)):
            for text in ('Hello','سلام 123 FPS'):
                small=engine.caption_bitmap(text,w,h,scale=.5)
                normal=engine.caption_bitmap(text,w,h)
                large=engine.caption_bitmap(text,w,h,scale=2)
                self.assertLess(small.width,normal.width)
                self.assertGreater(large.width,normal.width)
                self.assertGreater(large.height,normal.height)
                self.assertGreaterEqual(large.width,normal.width*1.8)
                self.assertLessEqual(large.width,w)

    @unittest.skipUnless(os.name!='nt','export test runs on Linux')
    def test_export_actual_pixels(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            Image.new('RGB',(640,360),'black').save(p/'input.png')
            for w,h in ((1280,720),(1080,1920)):
                widths=[]
                for scale in (.5,2):
                    clip=engine.Clip(str(p/'input.png'),'image',end=.25,caption='HELLO',caption_x=.5,caption_y=.4,caption_scale=scale)
                    engine.render(engine.Project(clips=[clip],width=w,height=h),str(p/'out.mp4'))
                    subprocess.run([engine.get_ffmpeg(),'-loglevel','error','-y','-i',str(p/'out.mp4'),'-frames:v','1',str(p/'frame.png')],check=True)
                    with Image.open(p/'frame.png') as im:
                        box=im.convert('L').point(lambda v:255 if v>180 else 0).getbbox()
                        widths.append(box[2]-box[0])
                        self.assertAlmostEqual((box[1]+box[3])/2/h,.4,delta=.02)
                self.assertGreater(widths[1],widths[0]*3)

    def test_gui_resize(self):
        import tkinter as tk
        tree=ast.parse((ROOT/'source'/'app.py').read_text(encoding='utf-8'))
        studio=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Studio')
        methods=[n for n in studio.body if isinstance(n,ast.FunctionDef) and
                 (n.name.startswith('_caption_') or n.name in ('_display_monitor_frame','_paint_caption_monitor'))]
        ns=dict(engine=engine,Image=Image,ImageDraw=ImageDraw,ImageTk=ImageTk,ACCENT2='#5abacb',os=os,tk=tk)
        exec(compile(ast.Module(body=methods,type_ignores=[]),'app_methods','exec'),ns)
        root=tk.Tk()
        try:
            root.geometry('640x480')
            label=tk.Label(root,bd=0,highlightthickness=0);label.pack(fill='both',expand=True)
            root.update()
            clip=engine.Clip('test','image',caption='Drag me')
            class Dummy:pass
            for method in methods:setattr(Dummy,method.name,ns[method.name])
            a=Dummy();a.project=engine.Project(clips=[clip]);a.playhead=0;a.exporting=False
            a.preview_label=label;a.preview_count=0;a._caption_drag=a._caption_resize=a._caption_cache=a._caption_hit=a._caption_monitor=None
            a.selected=0;a.caption_size_var=tk.StringVar(value='100')
            a._stop_preview_audio=lambda:None;a._invalidate_monitor_fx=lambda:None
            saved=[];a._snapshot=lambda:saved.append(copy.deepcopy(a.project));a.status_var=tk.StringVar()
            label.bind('<Button-1>',a._caption_press)
            label.bind('<B1-Motion>',a._caption_move)
            label.bind('<ButtonRelease-1>',a._caption_release)
            a._display_monitor_frame(Image.new('RGB',(640,360)),(clip,clip.caption))
            root.update()
            sx,sy=a._caption_corners(a._caption_hit)[3]
            label.event_generate('<ButtonPress-1>',x=sx,y=sy)
            label.event_generate('<Motion>',x=sx+35,y=sy+15,state=256)
            label.event_generate('<Motion>',x=sx+55,y=sy+20,state=256)
            label.event_generate('<ButtonRelease-1>',x=sx+55,y=sy+20)
            root.update()
            self.assertGreater(clip.caption_scale,1.5)
            self.assertEqual((clip.caption_x,clip.caption_y),(.5,.8))
            self.assertEqual(len(saved),1)
            self.assertEqual(saved[0].clips[0].caption_scale,1.)
            self.assertAlmostEqual(float(a.caption_size_var.get()),clip.caption_scale*100,delta=.1)
        finally:root.destroy()

if __name__=='__main__':unittest.main()
