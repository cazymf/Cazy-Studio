import ast
import os
import sys
import tempfile
import unittest
from pathlib import Path
from PIL import Image,features
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
import engine

class ArabicCaptions(unittest.TestCase):
    def test_direction_and_mixed_runs(self):
        self.assertEqual(engine._caption_direction('123 مرحبا'),'rtl')
        self.assertEqual(engine._caption_direction('Cazy مرحبا'),'ltr')
        self.assertEqual(engine._caption_visual_text('سلام','rtl'),'\ufee1\ufefc\ufeb3')
        mixed=engine._caption_visual_text('مرحبا 123 FPS (test)','rtl')
        self.assertTrue(mixed.startswith('FPS (test) 123 '))
        self.assertTrue(mixed.endswith('\ufe8e\ufe92\ufea3\ufeae\ufee3'))
        self.assertEqual(engine._caption_visual_text('Cazy 123 مرحبا','ltr')[:9],'Cazy 123 ')
        self.assertIn('😀',engine._caption_visual_text('مرحبا 😀 123','rtl'))

    def test_bitmap_png_and_project(self):
        text='سلام 123 FPS\nCazy Studio'
        bitmap=engine.caption_bitmap(text,1280,720,force_basic=True)
        self.assertIsNotNone(bitmap.getbbox())
        if features.check_feature('raqm'):
            self.assertIsNotNone(engine.caption_bitmap(text,1280,720).getbbox())
        clip=engine.Clip('test','image',caption=text,caption_x=.3,caption_y=.4)
        restored=engine.Project.from_json(engine.Project(clips=[clip]).to_json()).clips[0]
        self.assertEqual(restored.caption,text)
        self.assertEqual((restored.caption_x,restored.caption_y),(.3,.4))
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'caption.png'
            engine._generate_caption_png(text,str(path),1280,720,.2,.3)
            with Image.open(path) as image:
                box=image.getbbox()
                self.assertIsNotNone(box)
                self.assertAlmostEqual((box[0]+box[2])/2/1280,.2,delta=.03)
                self.assertAlmostEqual((box[1]+box[3])/2/720,.3,delta=.03)

    @unittest.skipIf(os.name!='nt' and not os.environ.get('DISPLAY'),'requires desktop')
    def test_clipboard(self):
        import tkinter as tk
        tree=ast.parse((ROOT/'source'/'app.py').read_text(encoding='utf-8'))
        studio=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Studio')
        names=('_paste_caption','_caption_keypress','_caption_context_menu','_bind_caption_clipboard')
        nodes=[n for n in studio.body if isinstance(n,ast.FunctionDef) and n.name in names]
        ns=dict(tk=tk,os=os)
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'caption_methods','exec'),ns)
        class Dummy:pass
        for name in names:setattr(Dummy,name,ns[name])
        root=tk.Tk()
        try:
            box=tk.Text(root,undo=True)
            box.pack()
            a=Dummy();a.caption_box=box;a.status_var=tk.StringVar()
            a._bind_caption_clipboard(box)
            root.update();box.focus_force();root.update()
            root.clipboard_clear()
            text='مرحبا 123 FPS\nCazy Studio'
            root.clipboard_append(text);root.update()
            box.event_generate('<<Paste>>');root.update()
            self.assertEqual(box.get('1.0','end-1c'),text)
            box.tag_add('sel','1.0','end-1c')
            root.clipboard_clear();root.clipboard_append('سلام');root.update()
            box.event_generate('<Control-v>');root.update()
            self.assertEqual(box.get('1.0','end-1c'),'سلام')
            box.mark_set('insert','end-1c')
            a._paste_caption()
            self.assertEqual(box.get('1.0','end-1c'),'سلامسلام')
        finally:root.destroy()

if __name__=='__main__':unittest.main()
