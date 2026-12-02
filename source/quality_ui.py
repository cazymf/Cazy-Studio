"""Tk quality enhancement dialog for Cazy Studio. All processing is asynchronous."""
from __future__ import annotations
import copy
import os
import queue
import tempfile
import threading
from version import APP_VERSION
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk, simpledialog
from PIL import Image, ImageDraw, ImageTk
import quality_engine as quality
import engine

BG='#0b101c';CARD='#141d2d';CARD2='#1c273a';TEXT='#edf3ff';MUTED='#92a4bd';ACCENT='#9b7cff';ACCENT2='#5abacb';GREEN='#50d2a3'

class QualityLab(tk.Toplevel):
    def __init__(self, master, suggested_path=None, timeline_clip=None, selected_preset=None, editor_fx_provider=None,
                 editor_timeline_provider=None,editor_timeline_renderer=None):
        super().__init__(master)
        self.title(f'Cazy Studio • Quality Lab v{APP_VERSION}')
        self.geometry('1100x880')
        self.minsize(940,670)
        self.configure(bg=BG)
        self.path=None
        self.info=None
        self.timeline_clip=copy.deepcopy(timeline_clip) if timeline_clip is not None else None
        self.use_timeline_trim=tk.BooleanVar(value=bool(timeline_clip))
        self.editor_fx_provider=editor_fx_provider
        self.editor_timeline_provider=editor_timeline_provider
        self.editor_timeline_renderer=editor_timeline_renderer
        self.export_editor_timeline=tk.BooleanVar(value=editor_timeline_provider is not None)
        self.include_editor_fx=tk.BooleanVar(value=editor_fx_provider is not None)
        self.options=quality.QualitySettings()
        self.busy=False
        self.cancel=threading.Event()
        self.jobs=queue.Queue()
        self.cache_dir=tempfile.TemporaryDirectory(prefix='cazy_compare_')
        self.compare_imgs=[]
        self.compare_tk=None
        self.last_export=None
        self.render_window=None
        self.render_popup_title=tk.StringVar(value='0.0%  •  Preparing')
        self.render_popup_stage=tk.StringVar(value='Waiting for the rendering pipeline…')
        self.render_popup_progress=tk.DoubleVar(value=0.)
        self.vars={}
        self._suspend_autosave=True
        self._autosave_task=None
        self.prefs_error=None
        try:
            self.prefs=quality.load_preferences()
        except ValueError as exc:
            self.prefs_error=str(exc)
            self.prefs=quality.empty_preferences()
        self._build()
        self._refresh_saved_presets()
        self._connect_autosave()
        self._suspend_autosave=False
        self._poll_after=self.after(100,self._poll)
        self.protocol('WM_DELETE_WINDOW',self._close)
        self.bind('<FocusIn>',self.refresh_editor_fx,add='+')
        if suggested_path and Path(suggested_path).is_file():
            self.load_path(str(suggested_path))
        if selected_preset and selected_preset != 'Use last-used settings':
            self.apply_named_preset(selected_preset)
        if self.prefs_error:
            self.status.set(self.prefs_error + '  •  Existing file was left untouched.')

    def label(self,parent,text,color=MUTED,size=10,bold=False):
        w=tk.Label(parent,text=text,bg=parent.cget('bg'),fg=color,
                   font=('Segoe UI',size,'bold' if bold else 'normal'),anchor='w')
        return w

    def button(self,parent,text,command,primary=False):
        return tk.Button(parent,text=text,command=command,bg=ACCENT if primary else CARD2,
                         fg='#11101e' if primary else TEXT,bd=0,padx=13,pady=8,
                         font=('Segoe UI',10,'bold'),cursor='hand2')

    def option(self,parent,name,field,choices,row,col=0):
        group=tk.Frame(parent,bg=CARD)
        group.grid(row=row,column=col,sticky='ew',padx=8,pady=5)
        self.label(group,name).pack(anchor='w')
        val=getattr(self.options,field)
        var=tk.StringVar(value=('Source FPS' if val==0 else str(val)) if field=='fps' else str(val))
        self.vars[field]=var
        cb=ttk.Combobox(group,values=choices,textvariable=var,state='readonly',width=27,style='Field.TCombobox')
        cb.pack(fill='x',pady=(3,0))
        cb.bind('<<ComboboxSelected>>',self._apply_preset if field=='preset' else lambda e:self._show_recipe())
        return cb

    def slider(self,parent,name,field,low,high,row,col=0):
        g=tk.Frame(parent,bg=CARD);g.grid(row=row,column=col,sticky='ew',padx=8,pady=(5,2))
        self.label(g,name).pack(anchor='w')
        var=tk.IntVar(value=getattr(self.options,field));self.vars[field]=var
        tk.Scale(g,from_=low,to=high,orient='horizontal',variable=var,
                 showvalue=True,highlightthickness=0,bd=0,
                 command=lambda _:self._show_recipe(),bg=CARD,fg=TEXT,troughcolor=CARD2,
                 length=235).pack(fill='x')

    def _build(self):
        top=tk.Frame(self,bg=BG)
        top.pack(fill='x',padx=19,pady=(17,9))
        self.label(top,'CAZY QUALITY LAB',ACCENT,20,True).pack(side='left')
        self.label(top,'Native 120/240 FPS • Quality before editing',MUTED,10).pack(side='left',padx=17)
        self.button(top,'Choose Video',self.choose).pack(side='right')
        source=tk.Frame(self,bg=CARD,padx=14,pady=11)
        source.pack(fill='x',padx=19,pady=(0,10))
        self.source_label=self.label(source,'No video selected',TEXT,11,True)
        self.source_label.pack(fill='x')
        self.source_details=self.label(source,'Select a source clip to analyze FPS, dimensions, and duration.',MUTED,9)
        self.source_details.pack(fill='x',pady=(4,0))
        self.trim_toggle=tk.Checkbutton(source,text='Use selected timeline clip trim (not the full original)',
                                        variable=self.use_timeline_trim,command=self._toggle_timeline_trim,
                                        bg=CARD,fg=GREEN,selectcolor=CARD2,activebackground=CARD,
                                        activeforeground=GREEN,highlightthickness=0,anchor='w')
        self.trim_toggle.pack(fill='x',pady=(8,0))
        self.trim_description=self.label(source,'',GREEN,9)
        self.trim_description.pack(fill='x',pady=(2,0))
        self.editor_fx_toggle=tk.Checkbutton(source,text='Include Editor Video FX',variable=self.include_editor_fx,
            command=self.refresh_editor_fx,bg=CARD,fg=GREEN,selectcolor=CARD2,activebackground=CARD,
            activeforeground=GREEN,highlightthickness=0,anchor='w')
        self.editor_fx_toggle.pack(fill='x',pady=(2,0))
        self.editor_timeline_toggle=tk.Checkbutton(source,text='Export EDITED timeline (cuts, canvas, text, FX and Editor render settings)',
            variable=self.export_editor_timeline,command=self._refresh_editor_timeline,
            bg=CARD,fg=GREEN,selectcolor=CARD2,activebackground=CARD,activeforeground=GREEN,highlightthickness=0,anchor='w')
        self.editor_timeline_toggle.pack(fill='x',pady=(4,0))
        self.editor_timeline_label=self.label(source,'',MUTED,9)
        self.editor_timeline_label.pack(fill='x')
        self._refresh_editor_timeline()
        self.refresh_editor_fx()
        body=tk.Frame(self,bg=BG)
        body.pack(fill='both',expand=True,padx=19)
        body.grid_columnconfigure(0,weight=2)
        body.grid_columnconfigure(1,weight=1)
        controls=tk.Frame(body,bg=CARD,padx=10,pady=10)
        controls.grid(row=0,column=0,sticky='nsew',padx=(0,8))
        controls.grid_columnconfigure(0,weight=1)
        controls.grid_columnconfigure(1,weight=1)
        self.option(controls,'Quality profile','preset',quality.PRESETS,0,0)
        self.option(controls,'Output frame rate','fps',['Source FPS','30','60','120','240'],0,1)
        self.option(controls,'Resolution','resolution',list(quality.OUTPUT_SIZES),1,0)
        self.option(controls,'Frame generation','frame_method',['Native / Duplicate','Optical Flow','RIFE AI'],1,1)
        self.option(controls,'Upscaling method','upscale',['Lanczos','Real-ESRGAN Anime','Real-ESRGAN General'],2,0)
        self.option(controls,'Vertical framing','fit',['Fill / crop','Fit / black bars'],2,1)
        self.slider(controls,'Denoise','denoise',0,3,3,0)
        self.slider(controls,'Sharpening','sharpen',0,100,3,1)
        self.slider(controls,'Motion blur / temporal mix','motion_blur',0,3,4,0)
        self.slider(controls,'Saturation %','saturation',80,150,4,1)
        self.slider(controls,'Contrast %','contrast',80,130,5,0)
        self.option(controls,'Video encoder','encoder',['Auto / NVIDIA NVENC','CPU x264','HEVC / NVIDIA NVENC','AV1 / NVIDIA NVENC'],5,1)
        self.option(controls,'Encoding quality','quality',quality.QUALITY_LEVELS,6,0)
        self.option(controls,'AI speed / real frames','ai_speed',['Fast (30 FPS)','Balanced (60 FPS)','Every output frame'],7,0)
        self.option(controls,'Temporal effect','motion_blur_mode',['Temporal mix','Adaptive temporal smoothing','Cazy Fluid Motion','Cazy Fluid Motion / Optical Flow','Cazy Fluid Motion / RIFE GPU'],7,1)
        self.option(controls,'Fluid Motion shutter angle','fluid_shutter',['90','180','270','360'],9,0)
        self.option(controls,'GPU Motion quality','fluid_gpu_quality',['Fast','Balanced','Maximum'],9,1)
        self.option(controls,'Scene-cut blend protection','fluid_scene_guard',['On','Off'],10,0)
        disk=tk.Frame(controls,bg=CARD);disk.grid(row=8,column=0,columnspan=2,sticky='ew',padx=8,pady=(10,1))
        self.label(disk,'AI scratch workspace (cropped frames; automatically cleaned)',MUTED,9).pack(anchor='w')
        line2=tk.Frame(disk,bg=CARD);line2.pack(fill='x')
        self.vars['scratch_dir']=tk.StringVar(value='')
        tk.Entry(line2,textvariable=self.vars['scratch_dir'],bg=CARD2,fg=TEXT,insertbackground=TEXT,relief='flat').pack(side='left',fill='x',expand=True,padx=(0,6))
        self.button(line2,'Browse',self.choose_scratch).pack(side='right')
        timeframe=tk.Frame(controls,bg=CARD);timeframe.grid(row=6,column=1,sticky='ew',padx=8,pady=5)
        self.label(timeframe,'Start (s) / Duration (s, 0 = full)').pack(anchor='w')
        line=tk.Frame(timeframe,bg=CARD);line.pack(fill='x',pady=(4,0))
        self.vars['start']=tk.StringVar(value='0');self.vars['duration']=tk.StringVar(value='0')
        self.start_entry=tk.Entry(line,textvariable=self.vars['start'],width=10,bg=CARD2,fg=TEXT,insertbackground=TEXT,bd=0,disabledbackground=CARD2,disabledforeground=MUTED)
        self.start_entry.pack(side='left',fill='x',expand=True,padx=(0,5))
        self.duration_entry=tk.Entry(line,textvariable=self.vars['duration'],width=10,bg=CARD2,fg=TEXT,insertbackground=TEXT,bd=0,disabledbackground=CARD2,disabledforeground=MUTED)
        self.duration_entry.pack(side='left',fill='x',expand=True)

        side=tk.Frame(body,bg=CARD,padx=13,pady=12)
        side.grid(row=0,column=1,sticky='nsew')
        self.label(side,'A / B QUALITY COMPARISON',ACCENT2,11,True).pack(anchor='w',pady=(0,11))
        self.compare_panel=tk.Canvas(side,bg='#0b101b',height=194,highlightthickness=0)
        self.compare_panel.pack(fill='x')
        self.compare_panel.bind('<Configure>',lambda e:self._paint_compare())
        self.compare_split=tk.DoubleVar(value=0.5)
        tk.Scale(side,from_=0,to=1,resolution=.01,orient='horizontal',variable=self.compare_split,
                 bg=CARD,fg=TEXT,troughcolor=CARD2,highlightthickness=0,showvalue=0,
                 command=lambda e:self._paint_compare()).pack(fill='x')
        self.label(side,'Slide to compare original vs enhanced. Still previews exclude temporal and AI models.',MUTED,9).pack(anchor='w',pady=(1,12))
        self.button(side,'COMPARE CURRENT FRAME',self.compare).pack(fill='x',pady=4)
        self.button(side,'VIDEO QUALITY INSPECTOR',self.inspect_quality).pack(fill='x',pady=4)
        self.button(side,'TEMPORAL AI RESTORATION',self.configure_restoration).pack(fill='x',pady=4)
        for key, default in [('restoration_model','Off'),('restoration_repo',''),('restoration_weights',''),('restoration_python','')]:
            self.vars[key]=tk.StringVar(value=default)
        self.button(side,'RENDER 3-SECOND TEST',lambda:self.export(sample=True)).pack(fill='x',pady=4)
        self.button(side,'EXPORT ENHANCED MP4',lambda:self.export(sample=False),True).pack(fill='x',pady=(6,5))
        self.button(side,'Open Last Export',self.open_last).pack(fill='x',pady=4)
        self.button(side,'AI Addons Setup / Repair',self.addons_info).pack(fill='x',pady=4)
        self.button(side,'AI ENGINE STATUS',self.engine_status).pack(fill='x',pady=4)
        self.label(side,'MY RENDER PRESETS',ACCENT2,10,True).pack(anchor='w',pady=(10,4))
        self.saved_var=tk.StringVar(value='')
        self.saved_cb=ttk.Combobox(side,textvariable=self.saved_var,values=[],state='readonly',style='Field.TCombobox')
        self.saved_cb.pack(fill='x',pady=(0,4))
        preset_buttons=tk.Frame(side,bg=CARD);preset_buttons.pack(fill='x')
        self.button(preset_buttons,'SAVE',self.save_render_preset).pack(side='left',padx=(0,5))
        self.button(preset_buttons,'LOAD',self.load_render_preset).pack(side='left',padx=(0,5))
        self.button(preset_buttons,'DELETE',self.delete_render_preset).pack(side='left')
        self.recipe=self.label(side,'',MUTED,9)
        self.recipe.pack(fill='x',pady=(13,0))
        self.addons_label=self.label(side,'',MUTED,9)
        self.addons_label.pack(fill='x',pady=(8,0))
        self._show_recipe()

        foot=tk.Frame(self,bg=BG)
        foot.pack(fill='x',padx=19,pady=(10,15))
        self.status=tk.StringVar(value='Choose a video. Quality Lab never changes your original source.')
        self.label(foot,'PROCESS STATUS',ACCENT2,9,True).pack(anchor='w')
        tk.Label(foot,textvariable=self.status,fg=TEXT,bg=BG,anchor='w',justify='left',wraplength=790).pack(side='left',fill='x',expand=True,pady=(3,0))
        self.button(foot,'Show Render Window',self._show_render_window).pack(side='right',padx=(9,0))
        self.button(foot,'Cancel Job',self.cancel_job).pack(side='right',padx=(9,0))
        self.progress_title=tk.StringVar(value='0%  •  Ready')
        self.label(foot,'RENDER PROGRESS  •  Live processing FPS + ETA',ACCENT2,9,True).pack(anchor='w',pady=(9,0))
        tk.Label(foot,textvariable=self.progress_title,fg=GREEN,bg=BG,anchor='w',
                 font=('Segoe UI',10,'bold')).pack(fill='x',pady=(2,2))
        self.progress_bar=ttk.Progressbar(foot,orient='horizontal',mode='determinate',maximum=100)
        self.progress_bar.pack(fill='x',pady=(2,3))

    def engine_status(self):
        try:
            addons=quality.local_addons(Path(__file__).resolve().parent)
            lines=[f"{name}: {'Installed (files detected)' if path else 'Not installed'}"
                   for name,path in addons.items()]
            for model in ('RealBasicVSR','EGVSR'):
                result=quality.creative_vsr_preflight(model,self.vars['restoration_repo'].get(),
                    self.vars['restoration_weights'].get(),self.vars['restoration_python'].get())
                lines.append(model+': '+result['message'])
            lines.extend(['','GPU Fluid Motion requires RIFE. Use AI Addons Setup / Repair if it is missing.',
                          'RealBasicVSR and EGVSR require separate compatible Python environments.',
                          'Files detected does not establish GPU inference compatibility.'])
            messagebox.showinfo('AI engine status','\n'.join(lines),parent=self)
        except Exception as exc:messagebox.showerror('AI engine status',str(exc),parent=self)

    def configure_restoration(self):
        win=tk.Toplevel(self)
        win.title('Temporal AI restoration')
        win.configure(bg=BG)
        win.transient(self)
        fields=[('restoration_model','Model'),('restoration_repo','Model repository'),
                ('restoration_weights','Checkpoint'),('restoration_python','Python executable (optional)')]
        draft={key:tk.StringVar(value=self.vars[key].get()) for key,_ in fields}
        for i,(key,label) in enumerate(fields):
            self.label(win,label).grid(row=i,column=0,sticky='w',padx=10,pady=8)
            if key=='restoration_model':
                ttk.Combobox(win,textvariable=draft[key],values=['Off','RealBasicVSR','EGVSR'],state='readonly').grid(row=i,column=1,sticky='ew')
            else:
                ttk.Entry(win,textvariable=draft[key],width=55).grid(row=i,column=1,sticky='ew')
                def browse(k=key):
                    value=(filedialog.askdirectory(parent=win) if k=='restoration_repo'
                           else filedialog.askopenfilename(parent=win))
                    if value: draft[k].set(value)
                self.button(win,'Browse',browse).grid(row=i,column=2,padx=8)
        def save():
            model=draft['restoration_model'].get()
            if model!='Off':
                result=quality.creative_vsr_preflight(model,draft['restoration_repo'].get(),
                      draft['restoration_weights'].get(),draft['restoration_python'].get())
                if not result['ready']:
                    messagebox.showerror('Model setup',result['message'],parent=win)
                    return
            for key,_ in fields:
                self.vars[key].set(draft[key].get())
            self._schedule_autosave()
            self._show_recipe()
            win.destroy()
        self.label(win,'Requires external model code, weights and dependencies. EGVSR requires its video adapter.',MUTED,9).grid(row=4,column=0,columnspan=3,padx=10,pady=8)
        self.button(win,'Apply restoration settings',save,True).grid(row=5,column=0,columnspan=3,pady=10)
        win.grid_columnconfigure(1,weight=1)

    def inspect_quality(self):
        if not self.info:
            return
        try:
            opts = self._collect()
            w, h, fps = quality.output_specs(self.info, opts)
            info = self.info
            duration = float(getattr(info, 'duration', 0) or 0)
            source_fps = float(info.fps or 0)
            lines = [
                f'Source: {info.width} x {info.height} @ {source_fps:g} FPS',
                f'Source duration: {duration:.2f} seconds',
                f'Output: {w} x {h} @ {fps:g} FPS',
                f'Frame generation: {opts.frame_method}',
                f'Upscaler: {opts.upscale}',
                f'Temporal AI: {opts.restoration_model}',
                f'Temporal effect: {opts.motion_blur_mode}',
                f'Virtual shutter: {opts.fluid_shutter} degrees (Fluid Motion only)',
                f'Encoder requested: {opts.encoder}',
                f'Render start: {opts.start:.2f}s',
                f'Render duration: {opts.duration:.2f}s' if opts.duration else 'Render duration: remaining source',
                f'Editor Visual FX included: {sum(x["enabled"] and x["amount"]>0 for x in self._editor_fx_stack())}',
                'Metadata and requested settings only; actual GPU use and perceptual quality require a rendered test.'
            ]
            if fps > source_fps and opts.frame_method == 'Native / Duplicate':
                lines.append('Output repeats frames; no new motion detail is synthesized.')
            if w > info.width or h > info.height:
                lines.append('Output dimensions exceed source in at least one axis.')
            from tkinter import messagebox
            messagebox.showinfo('Video quality inspector', '\n'.join(lines), parent=self)
        except Exception as exc:
            from tkinter import messagebox
            messagebox.showerror('Video quality inspector', str(exc), parent=self)

    def set_editor_timeline(self,provider,renderer):
        self.editor_timeline_provider=provider
        self.editor_timeline_renderer=renderer
        self.export_editor_timeline.set(provider is not None)
        self._refresh_editor_timeline()

    def _refresh_editor_timeline(self):
        available=self.editor_timeline_provider is not None and self.editor_timeline_renderer is not None
        self.editor_timeline_toggle.configure(state='normal' if available else 'disabled')
        if not available:self.export_editor_timeline.set(False)
        self.editor_timeline_label.configure(text=('Edited timeline export uses Editor settings; Lab controls and A/B preview are source-only.'
            if self.export_editor_timeline.get() else 'Source-only enhancement: no Editor canvas or captions.'))

    def set_editor_fx_provider(self,provider):
        self.editor_fx_provider=provider
        self.include_editor_fx.set(provider is not None)
        self.refresh_editor_fx()

    def _editor_fx_stack(self):
        if self.editor_fx_provider is None or not self.include_editor_fx.get():return []
        return quality.visual_fx_validate(copy.deepcopy(self.editor_fx_provider()))

    def refresh_editor_fx(self,event=None):
        if not hasattr(self,'editor_fx_toggle'):return
        try:
            stack=self.editor_fx_provider() if self.editor_fx_provider is not None else []
            count=sum(bool(x.get('enabled',True)) and float(x.get('amount',50))>0 for x in stack)
            self.editor_fx_toggle.configure(text=f'Include Editor Video FX ({count} active)',state='normal' if self.editor_fx_provider is not None else 'disabled')
        except Exception:
            self.editor_fx_toggle.configure(text='Include Editor Video FX (check settings)')
        if hasattr(self,'recipe'):self._show_recipe()

    def choose_scratch(self):
        folder=filedialog.askdirectory(parent=self,title='Choose AI scratch folder on a drive with free space')
        if folder:self.vars['scratch_dir'].set(folder)

    def choose(self):
        path=filedialog.askopenfilename(parent=self,title='Select high-FPS source footage',filetypes=[('Video files','*.mp4 *.mov *.mkv *.avi *.webm *.m4v'),('All files','*.*')])
        if path:
            self.export_editor_timeline.set(False)
            self._refresh_editor_timeline()
            self.timeline_clip=None
            self.use_timeline_trim.set(False)
            self.include_editor_fx.set(False)
            self.refresh_editor_fx()
            self.load_path(path)

    def load_path(self,path):
        try:
            info=engine.probe(path)
            if info.kind!='video':raise ValueError('Only video files are supported')
            # Keep the current recipe when switching footage. On first open,
            # restore the previous session's recipe (never an old trim).
            if self.info is not None:
                opts=self._collect()
            elif self.prefs.get('last_used'):
                opts=quality.decode_settings(self.prefs['last_used'])
            else:
                opts=quality.suggested_settings(info)
            self._suspend_autosave=True
            self.path=path;self.info=info;self.options=opts
            self.source_label.configure(text=Path(path).name[:85])
            self.source_details.configure(text=quality.media_summary(info))
            self._apply_render_settings(opts)
            self.vars['start'].set('0')
            self.vars['duration'].set('0')
            self._toggle_timeline_trim()
            self.status.set(f'Loaded {info.fps:.2f} FPS footage. Your render recipe is preserved.')
            self._show_recipe()
        except Exception as exc:messagebox.showerror('Open footage',str(exc),parent=self)
        finally:self._suspend_autosave=False

    def _apply_render_settings(self,opts):
        # Preserve the selected clip's own trim. A saved preset should NEVER
        # change its start/end points or render the full source accidentally.
        for k,var in self.vars.items():
            if k in ('start','duration'):
                continue
            x=getattr(opts,k)
            var.set('Source FPS' if k=='fps' and x==0 else str(x))
        self._show_recipe()

    def _connect_autosave(self):
        for key, var in self.vars.items():
            if key not in ('start','duration'):
                var.trace_add('write',self._schedule_autosave)

    def _schedule_autosave(self,*_):
        if self._suspend_autosave:
            return
        if self._autosave_task is not None:
            self.after_cancel(self._autosave_task)
        self._autosave_task=self.after(650,self._save_last_used)

    def _save_last_used(self):
        self._autosave_task=None
        if self._suspend_autosave or self.prefs_error:
            return
        try:
            opts=self._collect()
            self.prefs['last_used']=quality.encode_settings(opts)
            quality.save_preferences(self.prefs)
        except (ValueError,OSError):
            pass  # The user can still correct an incomplete field; keep old settings.

    def _refresh_saved_presets(self):
        names=sorted(self.prefs['presets'],key=str.casefold)
        self.saved_cb['values']=names
        if self.saved_var.get() not in names:
            self.saved_var.set('')

    def save_render_preset(self):
        if self.busy:
            return
        try:
            opts=self._collect()
        except Exception as exc:
            messagebox.showerror('Save render preset',str(exc),parent=self)
            return
        name=simpledialog.askstring('Save render preset',
            'Name this render recipe (resolution, FPS, AI, encoder, filters):',
            parent=self, initialvalue=self.saved_var.get() or 'My Genshin Quality')
        if name is None:
            return
        try:
            name=quality.validate_name(name)
            previous=quality.matching_name(self.prefs,name)
            if previous is not None and not messagebox.askyesno('Replace saved preset',
                f'Replace preset "{previous}" with your current settings?',parent=self):
                return
            quality.store_named(self.prefs,name,opts)
            quality.save_preferences(self.prefs)
            self.prefs_error=None
            self._refresh_saved_presets()
            self.saved_var.set(name)
            self.status.set(f'Saved render preset "{name}". It stays available after updates.')
        except (OSError,ValueError) as exc:
            messagebox.showerror('Save render preset',str(exc),parent=self)

    def apply_named_preset(self, name):
        """Load a named recipe into every visible Quality Lab control."""
        if self.busy:
            return
        try:
            # Reload from disk so a newly saved or updated preset is applied.
            prefs = quality.load_preferences()
            if name not in prefs['presets']:
                raise ValueError('Saved render preset not found: ' + name)
            opts = quality.decode_settings(prefs['presets'][name])
            self._suspend_autosave = True
            self.prefs = prefs
            self._refresh_saved_presets()
            self.saved_var.set(name)
            self.options = opts
            self._apply_render_settings(opts)
            self.status.set(f'Loaded saved preset "{name}" from AutoDirector. '
                            'These are the actual saved settings.')
        except (OSError, ValueError) as exc:
            messagebox.showerror('Load saved Quality Lab preset',str(exc),parent=self)
        finally:
            self._suspend_autosave = False

    def load_render_preset(self):
        if self.busy:
            return
        name=self.saved_var.get()
        if not name:
            messagebox.showinfo('Saved presets','Choose a saved preset first.',parent=self)
            return
        try:
            opts=quality.decode_settings(self.prefs['presets'][name])
            self._suspend_autosave=True
            self._apply_render_settings(opts)
            self._show_recipe()
            self.status.set(f'Loaded "{name}". Your selected timeline trim is unchanged.')
        except (KeyError,ValueError) as exc:
            messagebox.showerror('Load render preset',str(exc),parent=self)
        finally:
            self._suspend_autosave=False
        self._save_last_used()

    def delete_render_preset(self):
        if self.busy:
            return
        name=self.saved_var.get()
        if not name:
            return
        if not messagebox.askyesno('Delete render preset',f'Delete "{name}"?',parent=self):
            return
        try:
            del self.prefs['presets'][name]
            quality.save_preferences(self.prefs)
            self._refresh_saved_presets()
            self.status.set(f'Deleted render preset "{name}".')
        except (OSError,KeyError) as exc:
            messagebox.showerror('Delete render preset',str(exc),parent=self)

    def _active_timeline_trim(self):
        clip=self.timeline_clip
        if (clip is None or not self.use_timeline_trim.get() or not self.path
                or os.path.normcase(os.path.abspath(clip.path)) != os.path.normcase(os.path.abspath(self.path))):
            return None
        return clip

    def _toggle_timeline_trim(self):
        clip=self._active_timeline_trim()
        if clip is not None:
            self.vars['start'].set(f'{clip.start:.3f}')
            self.vars['duration'].set(f'{clip.end-clip.start:.3f}')
            self.trim_description.configure(text=f'Will render ONLY {clip.end-clip.start:.2f}s: source {clip.start:.2f}s → {clip.end:.2f}s')
        else:
            self.trim_description.configure(text='Use Start / Duration below to choose a source range.')
        available=(self.timeline_clip is not None and self.path and
                   os.path.normcase(os.path.abspath(self.timeline_clip.path)) == os.path.normcase(os.path.abspath(self.path)))
        self.trim_toggle.configure(state='normal' if available else 'disabled')
        for widget in (self.start_entry,self.duration_entry):
            widget.configure(state='disabled' if clip is not None else 'normal')
        self._show_recipe()

    def _apply_preset(self,event=None):
        if not self.info:
            self._show_recipe();return
        # Choosing a preset updates the entire recipe while preserving the
        # selected clip in/out point; all settings remain freely editable.
        try:
            chosen=self.vars['preset'].get()
            oldstart=self.vars['start'].get();oldduration=self.vars['duration'].get()
            preset=quality.suggested_settings(self.info,chosen)
            for k,v in self.vars.items():
                if k in ('start','duration','scratch_dir'):continue
                x=getattr(preset,k)
                v.set('Source FPS' if k=='fps' and x==0 else str(x))
            self.vars['start'].set(oldstart)
            self.vars['duration'].set(oldduration)
            self._show_recipe()
        except Exception as exc:
            self.status.set('Preset error: '+str(exc))

    def _collect(self):
        opts=quality.QualitySettings()
        for k,var in self.vars.items():
            raw=str(var.get()).strip()
            if k in ('start','duration'): value=float(raw)
            elif k=='fps': value=0 if raw=='Source FPS' else int(raw)
            elif k in ('denoise','sharpen','motion_blur','contrast','saturation','fluid_shutter'):value=int(raw)
            else:value=raw
            setattr(opts,k,value)
        clip=self._active_timeline_trim()
        if clip is not None:
            opts.start=float(clip.start)
            opts.duration=float(clip.end-clip.start)
        opts.validate()
        return opts

    def _show_recipe(self):
        try:
            opts=self._collect()
            if self.info:
                w,h,fps=quality.output_specs(self.info,opts)
                rate=quality.ai_processing_fps(self.info,opts,fps) if opts.upscale!='Lanczos' else fps
                scope=f'\nRender range: {opts.start:.2f}s → '+(f'{opts.start+opts.duration:.2f}s' if opts.duration else 'end of source')
                desc=f'Output: {w} × {h}  |  {fps} FPS\n{opts.upscale}  •  {opts.frame_method}\nAI real frames: {rate:g} FPS  •  {opts.encoder}'+scope
            else:desc='Video quality profiles\nBuilt-in FFmpeg or optional AI models'
            if opts.motion_blur_mode.startswith('Cazy Fluid Motion'):
                desc += f'\nVirtual shutter: {opts.fluid_shutter}° | blends before FPS reduction. Strength slider ignored.'
                desc += f'\nScene blend protection: {opts.fluid_scene_guard}'
                if opts.motion_blur_mode.endswith('RIFE GPU'):
                    a,b=quality.fluid_gpu_sampling(self.info.fps,fps,opts.fluid_gpu_quality) if self.info else (0,0)
                    desc += f'\nRIFE Vulkan: {a:g} → {b:g} → {fps if self.info else 0:g} FPS ({opts.fluid_gpu_quality})'
            if self.editor_fx_provider is not None:
                desc += '\nEditor Video FX: '+('Included' if self.include_editor_fx.get() else 'Bypassed')
            self.recipe.configure(text=desc)
            addons=quality.local_addons(Path(__file__).resolve().parent)
            self.addons_label.configure(text='RIFE: '+('Installed' if addons['RIFE'] else 'Not installed')+'  •  Real-ESRGAN: '+('Installed' if addons['Real-ESRGAN'] else 'Not installed'))
        except Exception:pass

    def _paint_compare(self):
        c=self.compare_panel
        w=max(60,c.winfo_width());h=max(50,c.winfo_height())
        if len(self.compare_imgs)<2:
            c.delete('all');c.create_text(w//2,h//2,text='Choose COMPARE CURRENT FRAME',fill=MUTED,font=('Segoe UI',10))
            return
        a,b=self.compare_imgs
        # letterbox both to same visual canvas size, independent of source aspect.
        def fitted(img):
            im=img.copy();im.thumbnail((w,h),Image.Resampling.LANCZOS)
            bg=Image.new('RGB',(w,h),'#090d15');bg.paste(im,((w-im.width)//2,(h-im.height)//2))
            return bg
        im_a=fitted(a);im_b=fitted(b)
        x=round(self.compare_split.get()*w)
        out=im_a.copy();out.paste(im_b.crop((x,0,w,h)),(x,0))
        d=ImageDraw.Draw(out);d.line((x,0,x,h),fill='#a98aff',width=3)
        self.compare_tk=ImageTk.PhotoImage(out)
        c.delete('all');c.create_image(0,0,image=self.compare_tk,anchor='nw')
        c.create_text(10,10,text='ORIGINAL',anchor='nw',fill='white',font=('Segoe UI',9,'bold'))
        c.create_text(w-10,10,text='ENHANCED',anchor='ne',fill='white',font=('Segoe UI',9,'bold'))

    def compare(self):
        if not self.path or self.busy:return
        try:opts=self._collect();fx_stack=self._editor_fx_stack()
        except Exception as exc:messagebox.showerror('Settings',str(exc),parent=self);return
        self.busy=True;self.status.set('Rendering original vs enhanced comparison frame…')
        t=opts.start+min(1.0,opts.duration/2 if opts.duration else 1.0)
        def work():
            try:
                a,b=quality.compare_images(self.path,t,opts,self.cache_dir.name,visual_fx_stack=fx_stack)
                self.jobs.put(('compare',a,b))
            except Exception as exc:self.jobs.put(('error',str(exc)))
        threading.Thread(target=work,daemon=True).start()

    def _show_render_window(self):
        """A dedicated, reusable window keeps progress visible above Quality Lab."""
        if self.render_window is not None:
            try:
                if self.render_window.winfo_exists():
                    self.render_window.deiconify()
                    self.render_window.lift()
                    self.render_window.focus_set()
                    return
            except tk.TclError:
                pass
        win=tk.Toplevel(self)
        self.render_window=win
        win.title('Cazy Studio • Live Render Progress')
        win.geometry('620x245')
        win.minsize(480,220)
        win.configure(bg=CARD)
        win.transient(self)
        # Closing hides progress; it does not kill hours of work.
        win.protocol('WM_DELETE_WINDOW',win.withdraw)
        panel=tk.Frame(win,bg=CARD,padx=19,pady=18)
        panel.pack(fill='both',expand=True)
        self.label(panel,'QUALITY LAB  •  RENDERING',ACCENT2,13,True).pack(
            anchor='w',pady=(0,12))
        tk.Label(panel,textvariable=self.render_popup_title,bg=CARD,fg=GREEN,
                 font=('Segoe UI',14,'bold'),anchor='w').pack(fill='x')
        bar=ttk.Progressbar(panel,orient='horizontal',mode='determinate',
                            maximum=100,variable=self.render_popup_progress)
        bar.pack(fill='x',pady=(12,10),ipady=4)
        tk.Label(panel,textvariable=self.render_popup_stage,bg=CARD,fg=TEXT,
                 font=('Segoe UI',10),anchor='w',justify='left',
                 wraplength=555).pack(fill='x',pady=(0,12))
        controls=tk.Frame(panel,bg=CARD)
        controls.pack(fill='x')
        self.render_popup_cancel=self.button(controls,'Cancel Render',self.cancel_job)
        self.render_popup_cancel.pack(side='right')
        self.button(controls,'Hide Window',win.withdraw).pack(side='right',padx=(0,8))
        win.lift()
        win.focus_set()
        # Work around Windows placing transient export windows behind the app.
        if os.name=='nt':
            win.attributes('-topmost',True)
            win.after(450,lambda:win.attributes('-topmost',False)
                      if win.winfo_exists() else None)

    def _finish_render_window(self,description,successful=False):
        if self.render_window is None:
            return
        try:
            if not self.render_window.winfo_exists():
                return
            if successful:
                self.render_popup_progress.set(100.)
                self.render_popup_title.set('100.0%  •  Render complete')
            else:
                self.render_popup_title.set('RENDER STOPPED')
            self.render_popup_stage.set(description)
            self.render_popup_cancel.configure(state='disabled')
        except tk.TclError:
            pass

    def export(self,sample=False):
        if self.busy:return
        edited=self.export_editor_timeline.get()
        project=None
        try:
            if edited:
                if self.editor_timeline_provider is None or self.editor_timeline_renderer is None:
                    raise ValueError('Reopen Quality Lab from the Editor to export the edited timeline.')
                project=self.editor_timeline_provider()
                renderer=self.editor_timeline_renderer
                if sample:
                    left=3.;clips=[]
                    for clip in project.clips:
                        if left<.08:break
                        if clip.duration>left:clip.end=clip.start+left*clip.speed
                        clips.append(clip);left-=clip.duration
                    project.clips=clips
                    if not clips:raise ValueError('No edited clips available for sample.')
                opts=None;fx_stack=[]
            else:
                if not self.path:return
                opts=self._collect();fx_stack=self._editor_fx_stack()
        except Exception as exc:messagebox.showerror('Settings',str(exc),parent=self);return
        suggested=(('Cazy_Edited_Timeline' if edited else Path(self.path).stem)+('_test_3s' if sample else '_CazyQuality')+'.mp4')
        target=filedialog.asksaveasfilename(parent=self,title='Export enhanced MP4',initialfile=suggested,defaultextension='.mp4',filetypes=[('MP4 video','*.mp4')])
        if not target:return
        if not edited:self._save_last_used()
        source_path=str(self.path)
        self.busy=True;self.cancel.clear();self.status.set('Preparing edited timeline…' if edited else 'Preparing enhancement pipeline…')
        self.progress_bar['value']=0
        self.progress_title.set('0%  •  Preparing')
        self.render_popup_progress.set(0.)
        self.render_popup_title.set('0.0%  •  Preparing')
        self.render_popup_stage.set('Starting the Quality Lab rendering pipeline…')
        self._show_render_window()
        self.render_popup_cancel.configure(state='normal')
        def work():
            try:
                if edited:
                    result=renderer(project,target,project.render_pipeline,project.render_sampling,
                        lambda stage,cur,total:self.jobs.put(('render_progress',100*cur/max(1,total),stage,None,None)),self.cancel)
                else:
                    result=quality.render_quality(source_path,target,opts,
                                  lambda s:self.jobs.put(('status',s)),self.cancel,sample,
                                  root=str(Path(__file__).resolve().parent),
                                  progress=lambda pct,stage,done,total:self.jobs.put(('render_progress',pct,stage,done,total)),
                                  visual_fx_stack=fx_stack)
                self.jobs.put(('export',result))
            except Exception as exc:self.jobs.put(('error',str(exc)))
        threading.Thread(target=work,daemon=True).start()

    def cancel_job(self):
        if self.busy:
            self.cancel.set()
            self.status.set('Cancelling current job…')
            self.render_popup_stage.set('Cancelling render…')

    def open_last(self):
        if not self.last_export or not Path(self.last_export).is_file():
            messagebox.showinfo('Export','No completed export yet.',parent=self);return
        if os.name=='nt':os.startfile(self.last_export)
        else:
            import subprocess
            subprocess.Popen(['xdg-open',self.last_export])

    def addons_info(self):
        base=Path(__file__).resolve().parent
        guide=base/'Addons'/'README_AI_ADDONS.txt'
        msg=('True RIFE and Real-ESRGAN need their official portable Vulkan binaries and models.\n\n'
             'Cazy Studio can download both from GitHub when you explicitly approve.\n\n'
             'Install them now? (Opens the installer in a separate console.)')
        if os.name=='nt' and messagebox.askyesno('AI Addons Setup',msg,parent=self):
            installer=base/'Install_AI_Addons.bat'
            if not installer.exists():
                messagebox.showerror('AI Addons','Installer not found: '+str(installer),parent=self)
            else:
                os.startfile(str(installer))
                self.status.set('AI addon installer opened. Reopen Quality Lab after it completes.')
        elif os.name!='nt':
            messagebox.showinfo('AI Addons Setup','On Windows run Install_AI_Addons.bat, or manually extract the official ZIP packages.\n\n'+str(guide),parent=self)

    def _poll(self):
        try:
            while True:
                m=self.jobs.get_nowait()
                if m[0]=='status':self.status.set(m[1])
                elif m[0]=='render_progress':
                    pct,stage,done,total=m[1:]
                    pct=max(0.,min(100.,float(pct)))
                    self.progress_bar['value']=pct
                    detail=f'  •  {done:,}/{total:,} frames' if done is not None and total is not None else ''
                    self.progress_title.set(f'{pct:.1f}%  •  {stage}{detail}')
                    self.render_popup_progress.set(pct)
                    self.render_popup_title.set(f'{pct:.1f}%  •  Rendering')
                    self.render_popup_stage.set(f'{stage}{detail}')
                elif m[0]=='compare':
                    self.compare_imgs=[Image.open(m[1]).convert('RGB'),Image.open(m[2]).convert('RGB')]
                    self._paint_compare();self.busy=False;self.status.set('A/B frame generated. Slide the divider; AI and temporal effects are not included in this still.')
                elif m[0]=='export':
                    self.busy=False;self.last_export=m[1]
                    self.progress_bar['value']=100
                    self.progress_title.set('100%  •  Complete')
                    self.status.set('Export complete: '+m[1])
                    self._finish_render_window('Saved MP4: '+m[1],successful=True)
                    messagebox.showinfo('Cazy Quality Lab','Enhanced MP4 saved:\n'+m[1],parent=self)
                elif m[0]=='error':
                    self.busy=False
                    self.status.set('Failed: '+m[1][-350:])
                    self._finish_render_window('Error: '+m[1][-850:])
                    messagebox.showerror('Quality Lab',m[1][-1900:],parent=self)
        except queue.Empty:pass
        try:self._poll_after=self.after(120,self._poll)
        except tk.TclError:pass

    def _close(self):
        if self.busy:
            messagebox.showinfo('Processing','Cancel the running job before closing the window.',parent=self)
            return
        if self._autosave_task is not None:
            self.after_cancel(self._autosave_task)
            self._autosave_task=None
        self._save_last_used()
        self.destroy()

    def destroy(self):
        # Cancel scheduled Tk callbacks when the editor (or parent) shuts down.
        for name in ('_poll_after','_autosave_task'):
            task=getattr(self,name,None)
            if task:
                try:self.after_cancel(task)
                except tk.TclError:pass
                setattr(self,name,None)
        try:self.cache_dir.cleanup()
        except Exception:pass
        super().destroy()
