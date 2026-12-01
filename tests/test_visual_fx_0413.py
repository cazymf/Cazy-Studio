import ast
import os
import types
from typing import Callable
import math
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

source=Path(__file__).resolve().parents[1]/'source'/'quality_engine.py'
tree=ast.parse(source.read_text(encoding='utf-8'))
nodes=[n for n in tree.body if (isinstance(n,ast.FunctionDef) and n.name in
    ('visual_fx_validate','visual_fx_graph','visual_fx_preview','visual_fx_profile','visual_fx_preview_rgb')) or
    (isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in ('VISUAL_FX_NAMES','VISUAL_FX_PROFILES') for t in n.targets))]
ns=dict(math=math,Path=Path,shutil=shutil,subprocess=subprocess,tempfile=tempfile)
exec(compile(ast.Module(body=nodes,type_ignores=[]),str(source),'exec'),ns)
FF=shutil.which('ffmpeg')

class VisualFX(unittest.TestCase):
    def lut(self,folder):
        path=Path(folder)/"test's LUT.cube"
        path.write_text('TITLE "Identity"\nLUT_3D_SIZE 2\n0 0 0\n1 0 0\n0 1 0\n1 1 0\n0 0 1\n1 0 1\n0 1 1\n1 1 1\n',encoding='utf-8')
        return path
    def test_profiles(self):
        names=ns['VISUAL_FX_PROFILES']
        self.assertEqual(len(names),12)
        self.assertEqual(ns['visual_fx_profile']('Off / Original'),[])
        for name in names:
            stack=ns['visual_fx_profile'](name)
            if stack:
                original=stack[0]['amount']
                stack[0]['amount']=0
                self.assertEqual(ns['visual_fx_profile'](name)[0]['amount'],original)
        with self.assertRaises(ValueError):ns['visual_fx_profile']('Unknown')
    @unittest.skipUnless(FF,'requires FFmpeg')
    def test_render_all_profiles(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ns['VISUAL_FX_PROFILES']:
                stack=ns['visual_fx_profile'](name)
                graph=ns['visual_fx_graph'](stack,d)
                if not graph:continue
                p=subprocess.run([FF,'-hide_banner','-loglevel','error','-f','lavfi','-i','testsrc2=s=160x96:r=5:d=0.4','-vf',graph,'-f','null','-'],
                                 cwd=d,capture_output=True,timeout=45)
                self.assertEqual(p.returncode,0,name+': '+p.stderr.decode(errors='replace'))
    @unittest.skipUnless(FF,'requires FFmpeg')
    def test_glow_preserves_base_brightness(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ('Advanced Bloom','Anamorphic Glow'):
                for amount in (15,25,55,100):
                    graph=ns['visual_fx_graph']([{'name':name,'amount':amount}],d)
                    for value in (32,64,128,200):
                        p=subprocess.run([FF,'-hide_banner','-loglevel','error','-filter_threads','1',
                            '-f','rawvideo','-pixel_format','rgb24','-video_size','64x64','-i','-',
                            '-vf',graph+',format=rgb24','-frames:v','1','-f','rawvideo','-'],
                            input=bytes([value])*64*64*3,capture_output=True,timeout=20,cwd=d)
                        self.assertEqual(p.returncode,0,p.stderr.decode(errors='replace'))
                        self.assertEqual(len(p.stdout),64*64*3)
                        average=sum(p.stdout)/len(p.stdout)
                        self.assertGreaterEqual(average,value-3,(name,amount,value,average))
                        if value<=128:self.assertLessEqual(average,value+3)
                        else:self.assertGreater(average,value)
    @unittest.skipUnless(FF,'requires FFmpeg')
    def test_profiles_do_not_crush_midtone(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ns['VISUAL_FX_PROFILES']:
                graph=ns['visual_fx_graph'](ns['visual_fx_profile'](name),d)
                if not graph:continue
                p=subprocess.run([FF,'-hide_banner','-loglevel','error','-filter_threads','1',
                    '-f','rawvideo','-pixel_format','rgb24','-video_size','64x64','-i','-',
                    '-vf',graph+',format=rgb24','-frames:v','1','-f','rawvideo','-'],
                    input=bytes([128])*64*64*3,capture_output=True,timeout=20,cwd=d)
                self.assertEqual(p.returncode,0,p.stderr.decode(errors='replace'))
                self.assertGreater(sum(p.stdout)/len(p.stdout),100,name)
    @unittest.skipUnless(FF,'requires FFmpeg')
    def test_program_monitor_rgb(self):
        with tempfile.TemporaryDirectory() as d:
            pixels=bytes([190,125,60])*64*64
            preview=ns['visual_fx_preview_rgb']
            self.assertEqual(preview(FF,pixels,64,64,[],d),pixels)
            for name in ('Balanced / Recommended','Maximum / Ultra Detail','Combat / Elemental Glow'):
                stack=ns['visual_fx_profile'](name)
                result=preview(FF,pixels,64,64,stack,d)
                self.assertEqual(len(result),len(pixels))
                self.assertNotEqual(result,pixels)
                self.assertGreater(sum(result)/len(result),95,name)
    def test_monitor_wiring(self):
        app=ast.parse((source.parent/'app.py').read_text(encoding='utf-8'))
        studio=next(n for n in app.body if isinstance(n,ast.ClassDef) and n.name=='Studio')
        methods={n.name:ast.unparse(n) for n in studio.body if isinstance(n,ast.FunctionDef)}
        self.assertIn('self._fx_preview_worker.submit',methods['_poll_preview'])
        self.assertIn('self._display_monitor_frame',methods['_poll_preview'])
        self.assertIn('self._invalidate_monitor_fx()',methods['seek'])
        self.assertIn('self._invalidate_monitor_fx()',methods['_refresh_all'])
        self.assertIn('self._fx_preview_worker.close()',methods['on_close'])
    @unittest.skipUnless(FF,'requires FFmpeg')
    def test_quality_lab_actual_export_with_fx(self):
        funcs={'render_quality','compare_images'}
        scope=dict(ns)
        scope.update(os=os,Callable=Callable,QualitySettings=object,
            engine=types.SimpleNamespace(get_ffmpeg=lambda:FF,probe=lambda p:types.SimpleNamespace(kind='video',duration=4.,width=160,height=96,fps=10,has_audio=True)),
            output_specs=lambda info,opts:(160,96,10),
            _start_duration=lambda info,opts,sample:3. if sample else 4.,
            _nvenc_codec=lambda encoder:False,
            _run_ai_sequence=lambda *args:None,
            _filter_chain=lambda *args,**kw:['format=yuv420p'],
            _encode_options=lambda *args:['-c:v','libx264','-crf','15'],
            _cazy_subprocess_flags=lambda:0,
            RenderSpeedMeter=lambda:types.SimpleNamespace(describe=lambda *a:''),
            _run=lambda cmd,*args,**kw:subprocess.run(cmd,check=True,capture_output=True,cwd=kw.get('cwd'),timeout=40),
            __file__=str(source))
        code=ast.Module(body=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in funcs],type_ignores=[])
        exec(compile(code,str(source),'exec'),scope)
        opts=types.SimpleNamespace(validate=lambda:None,restoration_model='Off',motion_blur_mode='Temporal mix',
            encoder='CPU x264',upscale='Lanczos',frame_method='Native / Duplicate',scratch_dir='',start=0.)
        opts.clone=lambda:types.SimpleNamespace(**vars(opts))
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'input.mp4'
            subprocess.run([FF,'-hide_banner','-loglevel','error','-f','lavfi','-i','testsrc2=size=160x96:rate=10:duration=4','-f','lavfi','-i','sine=frequency=440:duration=4','-c:v','libx264','-c:a','aac','-shortest',str(p)],check=True)
            stack=[{'name':'Cinematic Vignette','amount':100},{'name':'Advanced Bloom','amount':50},{'name':'3D LUT Import (.cube)','amount':50,'lut':str(self.lut(d))}]
            def decoded(path):
                return subprocess.check_output([FF,'-hide_banner','-loglevel','error','-i',str(path),'-frames:v','1','-f','rawvideo','-pix_fmt','rgb24','-'])
            for sample in (True,False):
                original=Path(d)/f'original_{sample}.mp4'
                enhanced=Path(d)/f'enhanced_{sample}.mp4'
                scope['render_quality'](str(p),str(original),opts,sample=sample)
                scope['render_quality'](str(p),str(enhanced),opts,sample=sample,visual_fx_stack=stack)
                a,b=decoded(original),decoded(enhanced)
                self.assertEqual(len(a),len(b))
                self.assertGreater(sum(abs(x-y) for x,y in zip(a,b))/len(a),2.)
                self.assertTrue(subprocess.check_output([FF,'-hide_banner','-loglevel','error','-i',str(enhanced),'-map','0:a:0','-t','0.1','-f','s16le','-']))
            a,b=scope['compare_images'](str(p),0.,opts,d,visual_fx_stack=stack)
            self.assertNotEqual(decoded(a),decoded(b))
    def test_quality_lab_fx_wiring(self):
        ui=ast.parse((source.parent/'quality_ui.py').read_text(encoding='utf-8'))
        lab=next(n for n in ui.body if isinstance(n,ast.ClassDef) and n.name=='QualityLab')
        methods={n.name:ast.unparse(n) for n in lab.body if isinstance(n,ast.FunctionDef)}
        for name in ('export','compare'):
            self.assertIn('visual_fx_stack=fx_stack',methods[name])
            self.assertIn('self._editor_fx_stack()',methods[name])
    def test_validation(self):
        with self.assertRaises(ValueError):ns['visual_fx_validate']([{'name':'invalid'}])
        with self.assertRaises(ValueError):ns['visual_fx_validate']([{'name':'Vibrance','amount':float('nan')}])
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(ns['visual_fx_graph']([{'name':'Vibrance','amount':0}],d),'')
            self.assertEqual(ns['visual_fx_graph']([{'name':'Vibrance','enabled':False}],d),'')
    @unittest.skipUnless(FF,'requires FFmpeg')
    def test_all_effects_and_stack(self):
        with tempfile.TemporaryDirectory() as d:
            lut=self.lut(d)
            stack=[{'name':n,'amount':55,'red':20,'green':-5,'blue':10,'lut':str(lut)} for n in ns['VISUAL_FX_NAMES']]
            for effects in [[x] for x in stack]+[stack]:
                graph=ns['visual_fx_graph'](effects,d)
                p=subprocess.run([FF,'-hide_banner','-loglevel','error','-f','lavfi','-i','testsrc2=s=160x96:r=5:d=0.4','-vf',graph,'-f','null','-'],
                                 cwd=d,capture_output=True,timeout=45)
                self.assertEqual(p.returncode,0,repr([x['name'] for x in effects])+': '+p.stderr.decode(errors='replace'))
            graph=ns['visual_fx_graph'](stack,d)
            self.assertNotIn(lut.name,graph)
            self.assertLess(graph.index('cas='),graph.index('vibrance='))
    @unittest.skipUnless(FF,'requires FFmpeg')
    def test_ab_preview(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'source.mp4'
            subprocess.run([FF,'-hide_banner','-loglevel','error','-f','lavfi','-i','testsrc2=s=160x96:r=5:d=1','-c:v','libx264',str(path)],check=True)
            a,b=ns['visual_fx_preview'](FF,str(path),.2,[{'name':'Cinematic Vignette','amount':100}],160,96)
            self.assertTrue(a.startswith(b'\x89PNG'));self.assertTrue(b.startswith(b'\x89PNG'));self.assertNotEqual(a,b)
            a,b=ns['visual_fx_preview'](FF,str(path),.2,[],160,96)
            self.assertEqual(a,b)

if __name__=='__main__':unittest.main()
