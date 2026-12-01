import ast
import os
import copy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from PIL import Image, ImageDraw

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
import engine

class CaptionTests(unittest.TestCase):
    def test_old_and_new_projects(self):
        old=engine.Project.from_json('{"format":"cazy-studio","version":1,"clips":[{"path":"x","kind":"image","caption":"hello"}]}')
        c=old.clips[0]
        self.assertEqual((c.caption_x,c.caption_y),(.5,.8))
        c.caption_x,c.caption_y=.21,.34
        restored=engine.Project.from_json(old.to_json()).clips[0]
        self.assertEqual((restored.caption_x,restored.caption_y),(.21,.34))
        self.assertEqual(copy.deepcopy(c).caption_x,.21)

    def test_position_and_render(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            Image.new('RGB',(640,360),'black').save(p/'input.png')
            for w,h in ((1280,720),(1080,1920)):
                c=engine.Clip(str(p/'input.png'),'image',end=.25,caption='HELLO',caption_x=.2,caption_y=.3)
                project=engine.Project(clips=[c],width=w,height=h)
                engine._generate_caption_png(c.caption,str(p/'caption.png'),w,h,c.caption_x,c.caption_y)
                box=Image.open(p/'caption.png').getbbox()
                self.assertAlmostEqual((box[0]+box[2])/2/w,.2,delta=.015)
                self.assertAlmostEqual((box[1]+box[3])/2/h,.3,delta=.015)
                engine.render(project,str(p/'out.mp4'))
                subprocess.run([engine.get_ffmpeg(),'-loglevel','error','-y','-i',str(p/'out.mp4'),'-frames:v','1',str(p/'frame.png')],check=True)
                actual=Image.open(p/'frame.png').convert('L').point(lambda x:255 if x>180 else 0).getbbox()
                self.assertAlmostEqual((actual[0]+actual[2])/2/w,.2,delta=.02)
                self.assertAlmostEqual((actual[1]+actual[3])/2/h,.3,delta=.02)
            bitmap=engine.caption_bitmap('Line one\nLine two',1280,720)
            self.assertEqual(engine.caption_placement(1280,720,*bitmap.size,0,0),(0,0))
            self.assertEqual(engine.caption_placement(1280,720,*bitmap.size,1,1),(1280-bitmap.width,720-bitmap.height))

    def test_gui_drag(self):
        import tkinter as tk
        from PIL import ImageTk
        tree=ast.parse((ROOT/'source'/'app.py').read_text(encoding='utf-8'))
        studio=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Studio')
        methods=[n for n in studio.body if isinstance(n,ast.FunctionDef) and
                 (n.name.startswith('_caption_') or n.name in ('_display_monitor_frame','_paint_caption_monitor'))]
        ns=dict(engine=engine,Image=Image,ImageDraw=ImageDraw,ImageTk=ImageTk,ACCENT2='#5abacb',os=os,tk=tk)
        exec(compile(ast.Module(body=methods,type_ignores=[]),'app_methods','exec'),ns)
        root=tk.Tk()
        try:
            root.geometry('640x480')
            label=tk.Label(root,bd=0,highlightthickness=0)
            label.pack(fill='both',expand=True)
            root.update()
            c=engine.Clip('test','image',caption='Drag me')
            class Dummy:pass
            for method in methods:setattr(Dummy,method.name,ns[method.name])
            a=Dummy()
            a.project=engine.Project(clips=[c]);a.playhead=0;a.exporting=False
            a.preview_label=label;a.preview_count=0;a._caption_drag=a._caption_cache=a._caption_hit=a._caption_monitor=None
            a._stop_preview_audio=lambda:None;a._invalidate_monitor_fx=lambda:None
            saved=[];a._snapshot=lambda:saved.append(copy.deepcopy(a.project))
            a.status_var=tk.StringVar()
            label.bind('<Button-1>',a._caption_press)
            label.bind('<B1-Motion>',a._caption_move)
            label.bind('<ButtonRelease-1>',a._caption_release)
            label.bind('<Button-3>',a._caption_reset)
            a._display_monitor_frame(Image.new('RGB',(640,360)),(c,c.caption))
            root.update()
            _,left,top,fw,fh,x,y,bw,bh=a._caption_hit
            sx=int(left+x+bw/2);sy=int(top+y+bh/2)
            label.event_generate('<ButtonPress-1>',x=sx,y=sy)
            label.event_generate('<Motion>',x=sx-120,y=sy-100,state=256)
            label.event_generate('<Motion>',x=sx-150,y=sy-120,state=256)
            label.event_generate('<ButtonRelease-1>',x=sx-150,y=sy-120)
            root.update()
            self.assertLess(c.caption_x,.4)
            self.assertLess(c.caption_y,.6)
            self.assertEqual(len(saved),1)
            self.assertEqual(saved[0].clips[0].caption_x,.5)
            _,left,top,fw,fh,x,y,bw,bh=a._caption_hit
            label.event_generate('<Button-3>',x=int(left+x+bw/2),y=int(top+y+bh/2))
            self.assertEqual((c.caption_x,c.caption_y),(.5,.8))
        finally:root.destroy()

if __name__=='__main__':unittest.main()
