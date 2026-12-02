import ast
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
import engine

class EditorTemplates(unittest.TestCase):
    def example(self):
        p=engine.Project(width=1080,height=1920,fps=60,canvas_mode='blur',
            canvas_blur=43,canvas_brightness=72,render_pipeline='RIFE AI + Anime',
            render_sampling='Balanced (60 FPS)',render_quality='Balanced')
        c=engine.Clip('source.mp4','video',1,3,caption='مرحبا',caption_x=.31,caption_y=.18,
            caption_scale=1.5,foreground_scale=2.2,foreground_x=.42,foreground_y=.64)
        p.clips=[c];p._cazy_visual_fx=[{'name':'Vibrance','amount':25}]
        return p,c

    def test_capture_apply_existing_and_future(self):
        p,c=self.example()
        data=engine.template_capture(p,c)
        self.assertNotIn('caption',data['style'])
        self.assertNotIn('source.mp4',json.dumps(data))
        q=engine.Project(clips=[engine.Clip('new.mp4','video',2,9,speed=.5,volume=.4,caption='New words')],music_path='song.mp3')
        old=copy.deepcopy(q)
        engine.template_apply(q,'TikTok',data)
        self.assertEqual((q.width,q.height,q.fps),(1080,1920,60))
        self.assertEqual((q.canvas_mode,q.canvas_blur,q.canvas_brightness),('blur',43,72))
        self.assertEqual((q.render_pipeline,q.render_sampling,q.render_quality,q.crf),('RIFE AI + Anime','Balanced (60 FPS)','Balanced',engine.TEMPLATE_QUALITIES['Balanced']))
        self.assertEqual(q._cazy_visual_fx,p._cazy_visual_fx)
        q._cazy_visual_fx[0]['amount']=99
        self.assertEqual(data['effects'][0]['amount'],25)
        for field in engine.TEMPLATE_STYLE_FIELDS:self.assertEqual(getattr(q.clips[0],field),getattr(c,field))
        for field in ('path','start','end','speed','volume','caption'):self.assertEqual(getattr(q.clips[0],field),getattr(old.clips[0],field))
        self.assertEqual(q.music_path,old.music_path)
        restored=engine.Project.from_json(q.to_json())
        self.assertEqual(restored.render_pipeline,q.render_pipeline)
        self.assertEqual(restored.template_name,'TikTok')
        new=engine.Clip('third.mp4','video',caption='Different')
        engine.template_apply_clip(new,restored.template_clip_defaults)
        self.assertEqual(new.caption_scale,1.5)
        self.assertEqual(new.foreground_y,.64)
        self.assertEqual(new.caption,'Different')

    def test_optional_words_and_library(self):
        p,c=self.example()
        data=engine.template_capture(p,c,True)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'templates.json'
            self.assertEqual(engine.template_read_library(path),{})
            engine.template_write_library(path,{'TikTok ✨':data})
            engine.template_apply(p,'TikTok ✨',engine.template_read_library(path)['TikTok ✨'])
            self.assertEqual(p.template_clip_defaults['caption'],'مرحبا')
            self.assertEqual(p.template_name,'TikTok ✨')
            old=path.read_bytes()
            broken=copy.deepcopy(data);broken['format']['fps']=11
            with self.assertRaises(ValueError):engine.template_write_library(path,{'Broken':broken})
            self.assertEqual(path.read_bytes(),old)

    def test_editor_wiring(self):
        tree=ast.parse((ROOT/'source'/'app.py').read_text(encoding='utf-8'))
        studio=next(x for x in tree.body if isinstance(x,ast.ClassDef) and x.name=='Studio')
        methods={x.name:ast.unparse(x) for x in studio.body if isinstance(x,ast.FunctionDef)}
        self.assertIn('engine.template_apply_clip',methods['add_selected_media'])
        self.assertIn('not self.project.template_name',methods['add_selected_media'])
        self.assertIn('self.project.render_pipeline',methods['export_dialog'])
        self.assertIn('self.project.render_sampling',methods['export_dialog'])
        self.assertIn('self.project.render_quality',methods['export_dialog'])
        self.assertIn('engine.template_apply',methods['apply_editor_template'])
        self.assertIn('self._snapshot()',methods['apply_editor_template'])
        self.assertIn('engine.template_capture',methods['save_editor_template'])

if __name__=='__main__':unittest.main()
