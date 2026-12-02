import ast
import copy
import sys
import unittest
import tkinter as tk
from tkinter import ttk
from pathlib import Path
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
import engine
tree=ast.parse((ROOT/'source'/'app.py').read_text(encoding='utf-8'))
studio=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Studio')
names={'_bind_keys','_keyboard_edits_allowed','_split_shortcut','_timeline_click','split_at_playhead'}
ns={'tk':tk,'ttk':ttk,'engine':engine}
exec(compile(ast.Module(body=[n for n in studio.body if isinstance(n,ast.FunctionDef) and n.name in names],type_ignores=[]),'editor_methods','exec'),ns)

class SplitTests(unittest.TestCase):
    def test_source_trim_and_settings(self):
        c=engine.Clip('test.mp4','video',start=2,end=8,speed=2,caption='Hello',caption_scale=1.4,foreground_x=.3)
        c._cazy_audio_detached=True
        p=engine.Project(clips=[c],canvas_mode='blur')
        self.assertTrue(engine.split_clip(p,0,1))
        a,b=p.clips
        self.assertEqual((a.start,a.end,b.start,b.end),(2,4,4,8))
        self.assertAlmostEqual(p.duration,3)
        self.assertEqual(b.caption,'Hello')
        self.assertEqual(b.caption_scale,1.4)
        self.assertEqual(b.foreground_x,.3)
        self.assertTrue(b._cazy_audio_detached)
        self.assertFalse(engine.split_clip(p,0,0))
        slow=engine.Project(clips=[engine.Clip('x','video',end=2,speed=.25)])
        self.assertFalse(engine.split_clip(slow,0,.1))
        self.assertTrue(engine.split_clip(slow,0,.5))

    def test_shortcut_and_focus(self):
        try:root=tk.Tk()
        except tk.TclError:self.skipTest('Tk display unavailable')
        try:
            root.geometry('400x300')
            for n in names:setattr(root,n,ns[n].__get__(root))
            root.active_section='editor';root.exporting=False;root.playing=False
            root.timeline=tk.Canvas(root,width=300,height=100,takefocus=True);root.timeline.pack()
            root.preview_label=tk.Label(root,text='preview');root.preview_label.pack()
            entry=tk.Entry(root);entry.pack()
            root.project=engine.Project(clips=[engine.Clip('x','video',end=4)])
            root._audio_selected=root._music_selected=-1
            root.selected=0;root.playhead=1
            root.undo_stack=[];root.status_var=tk.StringVar(root)
            root._snapshot=lambda:root.undo_stack.append(copy.deepcopy(root.project))
            root._refresh_all=lambda:None
            root._selected_audio_items=lambda:([],root._music_selected)
            root._timeline_params=lambda:(0,50)
            root._track_rows=lambda:((10,40),(41,70),(71,100))
            root._detached_audio=lambda:[]
            root._music_segments=lambda:[]
            root.seek=lambda t:setattr(root,'playhead',t)
            root._show_inspector=root._draw_timeline=lambda:None
            root.timeline.bind('<Button-1>',root._timeline_click)
            root._bind_keys()
            root.update();root.focus_force();entry.focus_force();root.update()
            self.assertIs(root.focus_get(),entry)
            entry.event_generate('<KeyPress-s>');root.update()
            self.assertEqual(len(root.project.clips),1)
            root.timeline.event_generate('<Button-1>',x=50,y=20);root.update()
            self.assertIs(root.focus_get(),root.timeline)
            root.timeline.event_generate('<KeyPress-s>');root.update()
            self.assertEqual(len(root.project.clips),2)
            self.assertEqual(len(root.undo_stack),1)
            root.timeline.event_generate('<Button-1>',x=100,y=20);root.update()
            root.timeline.event_generate('<KeyPress-S>');root.update()
            self.assertEqual(len(root.project.clips),3)
            self.assertEqual(len(root.undo_stack),2)
            root._split_shortcut(SimpleNamespace(state=4))
            self.assertEqual(len(root.project.clips),3)
            root.playhead=3;root._music_selected=99
            root.split_at_playhead()
            self.assertEqual(len(root.project.clips),4)
        finally:root.destroy()

if __name__=='__main__':unittest.main()
