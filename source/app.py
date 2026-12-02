"""Cazy Studio 0.3.3 — project/source matching and high-FPS preview for Windows.
Open source Python/Tk UI; FFmpeg rendering lives in engine.py.
"""
from __future__ import annotations
import copy
import ctypes
import shutil
import wave
import json
import hashlib
import math
import random
import tempfile
import os
import queue
import traceback
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk, simpledialog

from PIL import Image, ImageDraw, ImageFont, ImageTk
import engine
import quality_engine
from version import APP_VERSION
import quality_ui
import quality_engine as autodirector_fullrun
import update_center
import engine as preview_tools
from preview_worker import PreviewDecoder

try:
    import cv2
except ImportError:
    cv2 = None

BG = '#0b101c'
CARD = '#141d2d'
CARD2 = '#1c273a'
BORDER = '#2a3952'
TEXT = '#edf3ff'
MUTED = '#92a4bd'
ACCENT = '#9b7cff'
ACCENT2 = '#5abacb'
GREEN = '#50d2a3'
RED = '#f0788f'
YELLOW = '#eac16f'

class Studio(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f'Cazy Studio v{APP_VERSION}  |  Editor GPU & AI')
        self.geometry('1530x930')
        self.minsize(1070, 710)
        self.configure(bg=BG)
        self.project = engine.Project()
        self.project_file: str | None = None
        self.media_paths: list[str] = []
        self.selected = -1
        self.playhead = 0.0
        self.playing = False
        self.play_last = time.monotonic()
        self.frame_last = 0.0
        self.preview_fps_var = tk.StringVar(value='30')
        self.preview_quality_var = tk.StringVar(value='Auto')
        self.preview_target = 30
        self.preview_actual = 0.0
        self.preview_count = 0
        self.preview_stats_from = time.monotonic()
        self.preview_decoder = PreviewDecoder()
        self._audio_device = _PreviewWavePlayer()
        self._audio_results = queue.Queue()
        self._audio_cancel = None
        self._audio_folder = None
        self._audio_file = None
        self._audio_pending = False
        self._audio_enabled = tk.BooleanVar(value=True)
        self.preview_generation = 0
        self._fx_preview_enabled=tk.BooleanVar(value=True)
        self._fx_preview_epoch=0
        self._fx_preview_serial=-1
        self._fx_preview_key=None
        self._fx_preview_worker=_MonitorFXWorker()
        self.preview_caption = (None, '')
        self._caption_monitor = None
        self._caption_hit = None
        self._caption_drag = None
        self._canvas_edit=False
        self._monitor_selection='frame'
        self._canvas_hit=None
        self._canvas_drag=None
        self._caption_resize = None
        self._caption_cache = None
        self._pending_resize = None
        self.quality_lab_window = None
        self.active_section = 'editor'
        self.cached_cap = None
        self.cached_path = None
        self.cached_pic = None
        self.cached_img = None
        self.preview_placeholder = None
        self.zoom = tk.DoubleVar(value=1.0)
        self.res_var = tk.StringVar(value='1280 × 720')
        self.fps_var = tk.StringVar(value='30')
        self.quality_var = tk.StringVar(value='High')
        self.template_var=tk.StringVar(value='')
        self.undo_stack = []
        self.redo_stack = []
        self.jobs = queue.Queue()
        self.export_cancel = threading.Event()
        self.exporting = False
        self.status_var = tk.StringVar(value='Ready. Import some footage to start editing.')
        self._make_styles()
        self._make_menu()
        self._make_layout()
        self._bind_keys()
        self._show_inspector()
        self._draw_timeline()
        self.after(32, self._tick)
        self.after(25, self._poll_preview)
        self.after(75, self._poll_preview_audio)
        self.after(120, self._poll_jobs)
        self.protocol('WM_DELETE_WINDOW', self.on_close)

    def _make_styles(self):
        style = ttk.Style(self)
        try: style.theme_use('clam')
        except tk.TclError: pass
        style.configure('Dark.TFrame', background=BG)
        style.configure('Card.TFrame', background=CARD)
        style.configure('Card.TLabel', background=CARD, foreground=TEXT, font=('Segoe UI', 10))
        style.configure('Muted.TLabel', background=CARD, foreground=MUTED, font=('Segoe UI', 9))
        style.configure('Field.TEntry', fieldbackground=CARD2, background=CARD2, foreground=TEXT, insertcolor=TEXT, bordercolor=BORDER)
        style.configure('Field.TCombobox', fieldbackground=CARD2, background=CARD2, foreground=TEXT,
                        arrowcolor=TEXT, bordercolor=BORDER)
        style.map('Field.TCombobox', fieldbackground=[('readonly',CARD2)], foreground=[('readonly',TEXT)])
        style.configure('Cazy.Horizontal.TProgressbar', troughcolor=CARD2, background=ACCENT, bordercolor=CARD2)

    def _make_menu(self):
        menu = tk.Menu(self, bg=CARD, fg=TEXT, activebackground=ACCENT, activeforeground='#101018', tearoff=0)
        filemenu = tk.Menu(menu, tearoff=0)
        filemenu.add_command(label='New Project                 Ctrl+N', command=self.new_project)
        filemenu.add_command(label='Open Project                 Ctrl+O', command=self.open_project)
        filemenu.add_command(label='Open Included Demo', command=self.open_demo)
        filemenu.add_command(label='Save Project                  Ctrl+S', command=self.save_project)
        filemenu.add_command(label='Save Project As...', command=lambda: self.save_project(True))
        filemenu.add_separator()
        filemenu.add_command(label='Import Media                    Ctrl+I', command=self.import_media)
        filemenu.add_command(label='GPU / AI Export                Ctrl+E', command=self.export_dialog)
        filemenu.add_command(label='Quality Lab                     Ctrl+L', command=self.open_quality_lab)
        filemenu.add_command(label='AutoDirector Workspace       Ctrl+B', command=self.open_autodirector)
        filemenu.add_command(label='Check for Updates', command=self.open_update_center)
        filemenu.add_separator()
        filemenu.add_command(label='Exit', command=self.on_close)
        editmenu = tk.Menu(menu, tearoff=0)
        editmenu.add_command(label='Undo                       Ctrl+Z', command=self.undo)
        editmenu.add_command(label='Redo                       Ctrl+Y', command=self.redo)
        editmenu.add_separator()
        editmenu.add_command(label='Split Clip at Playhead        S', command=self.split_at_playhead)
        editmenu.add_command(label='Duplicate Clip             Ctrl+D', command=self.duplicate_clip)
        editmenu.add_command(label='Remove Selected           Delete', command=self.remove_clip)
        menu.add_cascade(label='File', menu=filemenu)
        editmenu.add_command(label='Vector Motion Blur (RSMB-style)...',command=self.open_vector_motion)
        menu.add_cascade(label='Edit', menu=editmenu)
        templates=tk.Menu(menu,tearoff=0)
        templates.add_command(label='Save Current Setup as Template...',command=self.save_editor_template)
        templates.add_command(label='Apply Selected Template',command=self.apply_editor_template)
        templates.add_command(label='Delete Selected Template...',command=self.delete_editor_template)
        menu.add_cascade(label='Templates',menu=templates)
        self.config(menu=menu)

    def _button(self, parent, label, cmd, primary=False, width=None, small=False):
        b = tk.Button(parent, text=label, command=cmd, bg=ACCENT if primary else CARD2,
                      fg='#11101e' if primary else TEXT, activebackground='#ba9dff' if primary else BORDER,
                      activeforeground='#11101e' if primary else TEXT, borderwidth=0,
                      cursor='hand2', font=('Segoe UI', 9 if small else 10, 'bold'),
                      padx=12 if not small else 8, pady=7 if not small else 5,
                      width=width)
        return b

    def _label(self, parent, text, size=10, color=TEXT, bold=False, bg=CARD):
        return tk.Label(parent, text=text, fg=color, bg=bg,
                        font=('Segoe UI',size,'bold' if bold else 'normal'), anchor='w')

    def _make_layout(self):
        toolbar = tk.Frame(self, bg=BG, height=75)
        toolbar.pack(side='top',fill='x',padx=16,pady=(13,7))
        toolbar.pack_propagate(False)
        tk.Label(toolbar,text='CAZY',bg=BG,fg=ACCENT,font=('Segoe UI',22,'bold')).pack(side='left')
        tk.Label(toolbar,text='STUDIO',bg=BG,fg=TEXT,font=('Segoe UI',22,'bold')).pack(side='left',padx=(5,22))
        tk.Label(toolbar,text=f'v{APP_VERSION}',bg=BG,fg=MUTED,font=('Segoe UI',9)).pack(side='left',padx=(0,12))
        self._button(toolbar,'EDITOR',self.show_editor,small=True).pack(side='left',padx=(0,5))
        self._button(toolbar,'✦ AUTODIRECTOR',self.open_autodirector,True,small=True).pack(side='left')
        self._button(toolbar,'GPU / AI EXPORT ↗',self.export_dialog,True).pack(side='right',padx=(8,0))
        self._button(toolbar,'✦ QUALITY LAB',self.open_quality_lab,True).pack(side='right',padx=(8,0))
        self._button(toolbar,'↻ UPDATES',self.open_update_center,small=True).pack(side='right',padx=(8,0))
        self._button(toolbar,'Save Project',self.save_project).pack(side='right',padx=4)
        self._button(toolbar,'+ Import Media',self.import_media).pack(side='right',padx=4)
        self._button(toolbar,'Try Demo',self.open_demo,small=True).pack(side='right',padx=4)
        self._button(toolbar,'New',self.new_project,small=True).pack(side='right',padx=4)

        self.editor_workspace = tk.Frame(self,bg=BG)
        self.editor_workspace.pack(side='top',fill='both',expand=True)
        self.workspace_split=tk.PanedWindow(self.editor_workspace,orient='vertical',bg=BORDER,sashwidth=7,opaqueresize=True,bd=0)
        self.workspace_split.pack(fill='both',expand=True,padx=16,pady=3)
        content=tk.PanedWindow(self.workspace_split,orient='horizontal',bg=BORDER,sashwidth=7,opaqueresize=True,bd=0)
        self.content_split=content
        self.workspace_split.add(content,minsize=200,stretch='always')
        self.media_panel = tk.Frame(content,bg=CARD,highlightbackground=BORDER,highlightthickness=1,width=245)
        content.add(self.media_panel,minsize=130,width=245,stretch='never')
        self.media_panel.pack_propagate(False)
        self.preview_panel = tk.Frame(content,bg=CARD,highlightbackground=BORDER,highlightthickness=1)
        content.add(self.preview_panel,minsize=180,stretch='always')
        self.inspect_panel = tk.Frame(content,bg=CARD,highlightbackground=BORDER,highlightthickness=1,width=290)
        content.add(self.inspect_panel,minsize=170,width=290,stretch='never')
        self.inspect_panel.pack_propagate(False)

        self._label(self.media_panel,'MEDIA LIBRARY',11,ACCENT2,True).pack(anchor='w',padx=14,pady=(16,11))
        self._label(self.media_panel,'Import videos, images and audio.',9,MUTED).pack(anchor='w',padx=14)
        template_panel=tk.Frame(self.media_panel,bg=CARD2,padx=8,pady=6)
        template_panel.pack(fill='x',padx=12,pady=(8,0))
        self._label(template_panel,'EDITING TEMPLATES',9,ACCENT2,True,bg=CARD2).pack(anchor='w')
        self.template_combo=ttk.Combobox(template_panel,state='readonly',textvariable=self.template_var,width=14)
        self.template_combo.pack(fill='x',pady=(4,4))
        actions=tk.Frame(template_panel,bg=CARD2);actions.pack(fill='x')
        self._button(actions,'APPLY',self.apply_editor_template,True,small=True).pack(side='left',fill='x',expand=True,padx=(0,3))
        self._button(actions,'SAVE AS',self.save_editor_template,small=True).pack(side='left',fill='x',expand=True)
        self._reload_editor_templates()
        mf=tk.Frame(self.media_panel,bg=CARD)
        mf.pack(fill='x',padx=12,pady=12)
        self._button(mf,'+ Files',self.import_media,small=True).pack(side='left',padx=(0,5))
        self._button(mf,'→ Timeline',self.add_selected_media,small=True).pack(side='left')
        self.media_list=tk.Listbox(self.media_panel,bg=CARD,fg=TEXT,selectbackground='#43346e',
                                   selectforeground=TEXT,highlightthickness=0,bd=0,
                                   relief='flat',activestyle='none',font=('Segoe UI',10),exportselection=False)
        self.media_list.pack(fill='both',expand=True,padx=9,pady=(0,8))
        self.media_list.bind('<Double-Button-1>',lambda e:self.add_selected_media())
        self._button(self.media_panel,'♪ Set Background Music',self.pick_music,small=True).pack(fill='x',padx=12,pady=(4,3))
        self._button(self.media_panel,'♫ RANDOM SONG',self.pick_random_music,True,small=True).pack(fill='x',padx=12,pady=3)
        self._button(self.media_panel,'♫ MUSIC HUNTER',self.open_editor_music_hunter,small=True).pack(fill='x',padx=12,pady=3)
        self._button(self.media_panel,'Choose Shared Music Folder',self.choose_editor_music_folder,small=True).pack(fill='x',padx=12,pady=(3,7))
        self.music_status=self._label(self.media_panel,'No background audio',9,MUTED)
        self.music_status.pack(fill='x',padx=14,pady=(0,16))

        ph=tk.Frame(self.preview_panel,bg=CARD)
        ph.pack(fill='x',padx=16,pady=(14,8))
        self._label(ph,'PROGRAM MONITOR',11,ACCENT2,True).pack(side='left')
        self._label(ph,'PREVIEW FPS',9,MUTED).pack(side='left',padx=(15,5))
        self.preview_fps_cb=ttk.Combobox(ph,textvariable=self.preview_fps_var,values=['30','60','120'],width=5,state='readonly',style='Field.TCombobox')
        self.preview_fps_cb.pack(side='left')
        self.preview_fps_cb.bind('<<ComboboxSelected>>',self._change_preview_fps)
        self.preview_fps_stats=self._label(ph,'target 30 | actual --',9,MUTED)
        self.preview_fps_stats.pack(side='left',padx=(7,2))
        self.dim_label=self._label(ph,'PROJECT 1280 × 720  •  30 FPS',9,MUTED)
        self.dim_label.pack(side='right')
        monitor_settings = tk.Frame(self.preview_panel,bg=CARD)
        monitor_settings.pack(fill='x',padx=16,pady=(0,7))
        self._label(monitor_settings,'PREVIEW QUALITY',9,MUTED).pack(side='left',padx=(0,6))
        self.preview_quality_cb=ttk.Combobox(monitor_settings,textvariable=self.preview_quality_var,
            values=list(preview_tools.PREVIEW_QUALITIES),width=10,state='readonly',style='Field.TCombobox')
        self.preview_quality_cb.pack(side='left')
        self.preview_quality_cb.bind('<<ComboboxSelected>>',self._change_preview_quality)
        self._button(monitor_settings,'MATCH SOURCE',self.match_source,small=True).pack(side='right',padx=(6,0))
        self._button(monitor_settings,'PROJECT SETTINGS',self.project_settings_dialog,small=True).pack(side='right')
        self._button(monitor_settings,'CANVAS',self.canvas_template_dialog,small=True).pack(side='left',padx=(6,0))
        self.canvas_frame_btn=self._button(monitor_settings,'FRAME',self._canvas_toggle_edit,small=True)
        self.canvas_frame_btn.pack(side='left',padx=(4,0))
        self.preview_area=tk.Frame(self.preview_panel,bg='#070b13')
        self.preview_area.pack(fill='both',expand=True,padx=16,pady=(0,9))
        self.preview_area.bind('<Configure>',self._preview_resized)
        self.preview_label=tk.Label(self.preview_area,bg='#070b13',fg=MUTED,
                                    text='Drop footage into the timeline to start editing',
                                    font=('Segoe UI',13),bd=0,highlightthickness=0)
        self.preview_label.pack(fill='both',expand=True)
        self.preview_label.bind('<Button-1>',self._monitor_press)
        self.preview_label.bind('<B1-Motion>',self._monitor_move)
        self.preview_label.bind('<ButtonRelease-1>',self._monitor_release)
        self.preview_label.bind('<Motion>',self._monitor_hover)
        self.preview_label.bind('<Leave>',lambda e:self.preview_label.configure(cursor=''))
        self.preview_label.bind('<Button-3>',self._monitor_reset)
        self.preview_label.bind('<MouseWheel>',self._canvas_wheel)
        controls=tk.Frame(self.preview_panel,bg=CARD)
        controls.pack(fill='x',padx=16,pady=(2,15))
        self._button(controls,'◀  Frame',lambda:self.seek(self.playhead - 1/self.project.fps),small=True).pack(side='left')
        self.play_btn=self._button(controls,'▶  Play',self.toggle_play,width=9,small=True)
        self.play_btn.pack(side='left',padx=8)
        self._button(controls,'Frame  ▶',lambda:self.seek(self.playhead + 1/self.project.fps),small=True).pack(side='left')
        self._button(controls,'Audio On/Off',self.toggle_preview_audio,small=True).pack(side='left',padx=(8,0))
        self.fx_monitor_button=self._button(controls,'FX: ON',self._toggle_monitor_fx,small=True)
        self.fx_monitor_button.pack(side='left',padx=(5,0))
        self.clock_label=self._label(controls,'00:00.00 / 00:00.00',10,ACCENT2,True)
        self.clock_label.pack(side='right')

        self._label(self.inspect_panel,'CLIP INSPECTOR',11,ACCENT2,True).pack(anchor='w',padx=14,pady=(16,8))
        self._label(self.inspect_panel,'Choose a timeline clip to edit.',9,MUTED).pack(anchor='w',padx=14,pady=(0,10))
        self.inspect_content=tk.Frame(self.inspect_panel,bg=CARD)
        self.inspect_content.pack(fill='both',expand=True,padx=14,pady=4)

        timeline_shell=tk.Frame(self.workspace_split,bg=CARD,highlightbackground=BORDER,highlightthickness=1,height=330)
        self.workspace_split.add(timeline_shell,minsize=240,height=330,stretch='never')
        timeline_shell.pack_propagate(False)
        th=tk.Frame(timeline_shell,bg=CARD)
        th.pack(fill='x',padx=12,pady=(10,6))
        self._label(th,'TIMELINE',11,ACCENT2,True).pack(side='left',padx=(0,15))
        self._button(th,'✂ Split',self.split_at_playhead,small=True).pack(side='left',padx=3)
        self._button(th,'Duplicate',self.duplicate_clip,small=True).pack(side='left',padx=3)
        self._button(th,'←',lambda:self.move_clip(-1),small=True).pack(side='left',padx=3)
        self._button(th,'→',lambda:self.move_clip(1),small=True).pack(side='left',padx=3)
        self._button(th,'Remove',self.remove_clip,small=True).pack(side='left',padx=3)
        tk.Label(th,text='ZOOM',bg=CARD,fg=MUTED,font=('Segoe UI',9)).pack(side='right')
        tk.Scale(th,from_=0.6,to=4.0,resolution=0.1,orient='horizontal',variable=self.zoom,
                 command=lambda _:self._draw_timeline(),length=140,bd=0,sliderrelief='flat',
                 highlightthickness=0,bg=CARD,fg=TEXT,troughcolor=CARD2,showvalue=False).pack(side='right')

        self._button(th,'Reset Layout',self.reset_workspace,small=True).pack(side='left',padx=3)
        timeline_body=tk.Frame(timeline_shell,bg=CARD)
        timeline_body.pack(fill='both',expand=True,padx=11)
        self.track_header=tk.Canvas(timeline_body,bg=CARD,width=110,highlightthickness=0)
        self.track_header.pack(side='left',fill='y')
        self.track_header.bind('<Button-1>',self._track_header_click)
        self.track_header.bind('<B1-Motion>',self._track_header_drag)
        self.track_header.bind('<ButtonRelease-1>',lambda e:setattr(self,'_track_resize',None))
        self.track_weights=[1.35,1.,1.]
        self.timeline=tk.Canvas(timeline_body,bg='#0c1423',height=240,highlightthickness=0,takefocus=True)
        self.timeline.pack(side='left',fill='both',expand=True)
        sb=tk.Scrollbar(timeline_shell,orient='horizontal',command=self.timeline.xview)
        sb.pack(fill='x',padx=(121,11),pady=(0,5))
        self.after(200,self._restore_workspace)
        self._wave_cache={};self._wave_pending=set();self._wave_results=queue.Queue()
        self._wave_poll=self.after(250,self._poll_waveforms)
        self.timeline.configure(xscrollcommand=sb.set)
        self.timeline.bind('<Button-1>',self._timeline_click)
        self.timeline.bind('<B1-Motion>',self._timeline_drag)
        self.timeline.bind('<ButtonRelease-1>',self._timeline_release)
        self.timeline.bind('<Configure>',lambda _:self._draw_timeline())
        self.timeline.bind('<Button-3>',self._right_click_timeline)

        self.autodirector_workspace=tk.Frame(self,bg=BG)
        self.autodirector_view=AutoDirectorView(self.autodirector_workspace)
        self.autodirector_view.pack(fill='both',expand=True)
        footer=tk.Frame(self,bg=BG,height=25)
        self.footer=footer
        footer.pack(side='bottom',fill='x',padx=18)
        self.status_label=tk.Label(footer,textvariable=self.status_var,bg=BG,fg=MUTED,font=('Segoe UI',9),anchor='w')
        self.status_label.pack(side='left',fill='x',expand=True)
        self._label(footer,'QUALITY LAB  •  SOURCE MATCHING  •  HIGH-FPS MONITOR  •  S TO SPLIT',8,MUTED,bg=BG).pack(side='right')

    def _template_path(self):
        return self._workspace_path().with_name('editor_templates.json')

    def _reload_editor_templates(self):
        try:self._editor_templates=engine.template_read_library(self._template_path())
        except Exception as exc:
            self._editor_templates={}
            self.status_var.set('Cannot read editing templates: '+str(exc))
        names=sorted(self._editor_templates,key=str.casefold)
        self.template_combo.configure(values=names)
        if self.template_var.get() not in names:self.template_var.set(names[0] if names else '')

    def save_editor_template(self):
        if self.exporting:return
        if self.active_section!='editor':self.show_editor()
        dialog=tk.Toplevel(self)
        dialog.title('Save editing template')
        dialog.configure(bg=CARD);dialog.geometry('470x440');dialog.transient(self);dialog.grab_set()
        self._label(dialog,'SAVE YOUR CURRENT EDITING SETUP',13,ACCENT2,True).pack(anchor='w',padx=20,pady=(16,8))
        self._label(dialog,'Template name',10,MUTED).pack(anchor='w',padx=20)
        name=tk.StringVar(value=self.template_var.get() or 'My TikTok Template')
        ttk.Entry(dialog,textvariable=name).pack(fill='x',padx=20,pady=(3,8))
        clip=self.project.clips[self.selected] if 0<=self.selected<len(self.project.clips) else self.project.clip_at(self.playhead)[1]
        self._label(dialog,f'{self.project.width} × {self.project.height}  |  {self.project.fps} FPS  |  {len(getattr(self.project,"_cazy_visual_fx",[]))} effects',10,TEXT).pack(anchor='w',padx=20,pady=(0,6))
        pipeline=tk.StringVar(value=self.project.render_pipeline)
        sampling=tk.StringVar(value=self.project.render_sampling)
        quality=tk.StringVar(value=self.project.render_quality)
        for title,var,values in (('Render pipeline',pipeline,engine.TEMPLATE_PIPELINES),
                                 ('Render quality',quality,tuple(engine.TEMPLATE_QUALITIES)),
                                 ('AI sampling',sampling,engine.TEMPLATE_SAMPLING)):
            self._label(dialog,title,9,MUTED).pack(anchor='w',padx=20)
            ttk.Combobox(dialog,state='readonly',textvariable=var,values=values,style='Field.TCombobox').pack(fill='x',padx=20,pady=(3,7))
        include=tk.BooleanVar(value=False)
        tk.Checkbutton(dialog,text='Include actual caption wording (optional)',variable=include,bg=CARD,fg=TEXT,selectcolor=CARD2,activebackground=CARD,activeforeground=TEXT).pack(anchor='w',padx=20,pady=(3,3))
        tk.Label(dialog,text='Saves the selected clip’s framing and caption style for all clips. Apply any pending inspector changes first. Media, trims and music are not copied.',bg=CARD,fg=MUTED,wraplength=425,justify='left').pack(anchor='w',padx=20,pady=(2,7))
        def save():
            key=name.get().strip()
            if not key or len(key)>100:
                messagebox.showerror('Template','Enter a template name (1–100 characters).',parent=dialog);return
            try:
                library=engine.template_read_library(self._template_path())
                if key in library and not messagebox.askyesno('Replace template',f'Replace "{key}"?',parent=dialog):return
                settings=engine.template_capture(self.project,clip,include.get())
                settings['render']={'pipeline':pipeline.get(),'quality':quality.get(),'sampling':sampling.get()}
                if quality.get() in engine.TIKTOK_BITRATES:
                    settings['format']={'width':1080,'height':1920,'fps':60}
                    if pipeline.get() not in ('NVIDIA Fast','Standard editor'):settings['render']['pipeline']='NVIDIA Fast'
                settings['effects']=quality_engine.visual_fx_validate(settings['effects'])
                library[key]=engine.template_validate(settings)
                engine.template_write_library(self._template_path(),library)
                self._reload_editor_templates();self.template_var.set(key)
                self.status_var.set('Saved editing template: '+key)
                dialog.destroy()
            except Exception as exc:messagebox.showerror('Save template',str(exc),parent=dialog)
        self._button(dialog,'SAVE TEMPLATE',save,True).pack(fill='x',padx=20,pady=6)

    def apply_editor_template(self):
        if self.exporting:return
        key=self.template_var.get()
        if not key:
            messagebox.showinfo('Editing templates','Save a template first.');return
        try:
            data=engine.template_validate(engine.template_read_library(self._template_path())[key])
            data['effects']=quality_engine.visual_fx_validate(data['effects'])
            if self.active_section!='editor':self.show_editor()
            self._snapshot()
            engine.template_apply(self.project,key,data)
            self._canvas_edit=self.project.canvas_mode=='blur'
            self._monitor_selection='frame' if self._canvas_edit else 'text'
            self._refresh_all()
            self.status_var.set('Applied template: '+key+' — existing and future clips. Ctrl+Z to undo.')
        except Exception as exc:messagebox.showerror('Apply template',str(exc))

    def delete_editor_template(self):
        if self.exporting:return
        key=self.template_var.get()
        if not key:return
        if not messagebox.askyesno('Delete template',f'Delete "{key}" from your template library? Existing projects are unchanged.'):return
        try:
            library=engine.template_read_library(self._template_path())
            library.pop(key,None)
            engine.template_write_library(self._template_path(),library)
            self._reload_editor_templates()
            self.status_var.set('Deleted template: '+key)
        except Exception as exc:messagebox.showerror('Delete template',str(exc))

    def _workspace_path(self):
        return Path(os.environ.get('LOCALAPPDATA') or Path.home()/'.cazy_studio')/'CazyStudio'/'workspace.json'

    def _save_workspace(self):
        try:
            path=self._workspace_path();path.parent.mkdir(parents=True,exist_ok=True)
            data={'vertical':self.workspace_split.sash_coord(0)[1]/max(1,self.workspace_split.winfo_height()),
                  'horizontal':[self.content_split.sash_coord(i)[0]/max(1,self.content_split.winfo_width()) for i in (0,1)],
                  'tracks':self.track_weights}
            path.write_text(json.dumps(data),encoding='utf-8')
        except (OSError,ValueError,tk.TclError):pass

    def _restore_workspace(self):
        try:
            data=json.loads(self._workspace_path().read_text(encoding='utf-8'))
            self.update_idletasks()
            v=float(data['vertical']);h=[float(x) for x in data['horizontal']]
            self.workspace_split.sash_place(0,0,int(self.workspace_split.winfo_height()*v))
            for i in (0,1):self.content_split.sash_place(i,int(self.content_split.winfo_width()*h[i]),0)
            weights=[float(x) for x in data.get('tracks',[1.35,1.,1.])]
            if len(weights)==3 and all(math.isfinite(x) and x>0 for x in weights):self.track_weights=weights
            self._draw_timeline()
        except (OSError,ValueError,KeyError,IndexError,TypeError,tk.TclError):pass

    def reset_workspace(self):
        self.update_idletasks()
        self.workspace_split.sash_place(0,0,max(200,self.workspace_split.winfo_height()-330))
        self.content_split.sash_place(0,245,0)
        self.content_split.sash_place(1,max(430,self.content_split.winfo_width()-290),0)
        self.track_weights=[1.35,1.,1.]
        self._draw_timeline();self._save_workspace()

    def _track_rows(self):
        height=max(170,self.timeline.winfo_height())
        usable=height-30
        total=sum(self.track_weights)
        a=24
        rows=[]
        for weight in self.track_weights:
            b=a+usable*weight/total
            rows.append((a,b));a=b
        return rows

    def _track_header_click(self,event):
        rows=self._track_rows()
        self._track_resize=None
        for i in (0,1):
            if abs(event.y-rows[i][1])<=4:
                self._track_resize=(i,event.y,list(self.track_weights));return
        for i,(a,b) in enumerate(rows):
            if a<=event.y<b:
                track=('video','gameplay','music')[i]
                if event.y<a+19:return
                if event.x<35:self._toggle_track_mute(track)
                elif event.x<72:self._edit_track_controls(track,'volume')
                else:self._edit_track_controls(track,'effects')
                return

    def _track_header_drag(self,event):
        drag=getattr(self,'_track_resize',None)
        if not drag:return
        i,y,old=drag
        delta=(event.y-y)*sum(old)/max(1,self.timeline.winfo_height()-30)
        delta=max(.45-old[i],min(old[i+1]-.45,delta))
        self.track_weights=list(old)
        self.track_weights[i]+=delta;self.track_weights[i+1]-=delta
        self._draw_timeline()

    def _track_settings(self):
        settings=getattr(self.project,'_cazy_track_settings',None)
        if settings is None:
            settings={name:{'mute':False,'volume':1.,'effect':'None'} for name in ('video','gameplay','music')}
            self.project._cazy_track_settings=settings
        return settings

    def _toggle_track_mute(self,track):
        self._snapshot()
        item=self._track_settings()[track];item['mute']=not item['mute']
        self._refresh_all()

    def _edit_track_controls(self,track,mode):
        if track=='video' and mode=='effects':
            self.open_visual_fx();return
        item=self._track_settings()[track]
        if mode=='volume':
            value=simpledialog.askfloat('Track volume','Volume (0–200%)',initialvalue=item['volume']*100,minvalue=0,maxvalue=200,parent=self)
            if value is None:return
            self._snapshot();item['volume']=value/100.
        else:
            win=tk.Toplevel(self);win.title(track.title()+' effects');win.transient(self)
            var=tk.StringVar(value=item['effect'])
            choices=['None','Bass boost','Voice clarity','Low-pass','Compressor']
            ttk.Combobox(win,textvariable=var,values=choices,state='readonly').pack(padx=15,pady=15)
            def apply():
                self._snapshot();item['effect']=var.get();self._refresh_all();win.destroy()
            self._button(win,'Apply audio effect',apply,True).pack(padx=15,pady=(0,15))
            return
        self._refresh_all()

    def open_vector_motion(self):
        if self.exporting:return
        cfg=engine.vector_motion_validate(self.project.vector_motion)
        win=tk.Toplevel(self);win.title('Cazy Vector Motion Blur • RSMB-style')
        win.configure(bg=CARD);win.geometry('510x700');win.transient(self);win.grab_set()
        self._label(win,'VECTOR MOTION BLUR',15,ACCENT2,True).pack(anchor='w',padx=18,pady=(14,4))
        tk.Label(win,text='Dense optical flow • directional sampling • CPU processing. Applied to gameplay before canvas and captions. Still-frame previews do not show this temporal effect.',bg=CARD,fg=MUTED,wraplength=470,justify='left').pack(anchor='w',padx=18,pady=(0,8))
        preset=tk.StringVar(value='Custom')
        ttk.Combobox(win,textvariable=preset,values=tuple(engine.VECTOR_MOTION_PRESETS)+('Custom',),state='readonly').pack(fill='x',padx=18)
        vars={}
        for k in ('enabled','scene_guard','edge_protection'):vars[k]=tk.BooleanVar(value=cfg[k])
        for k,label in (('enabled','Enable vector motion blur'),('scene_guard','Scene-cut protection'),('edge_protection','Protect outer screen edges (approximate HUD mask)')):
            tk.Checkbutton(win,text=label,variable=vars[k],bg=CARD,fg=TEXT,selectcolor=CARD2,activebackground=CARD,activeforeground=TEXT).pack(anchor='w',padx=18)
        for k,label,lo,hi in (('amount','Blur amount (%)',0,200),('shutter','Shutter angle (degrees)',0,360),
                ('sensitivity','Motion sensitivity',0,100),('max_distance','Maximum blur length (px at 1920 long edge)',1,120),
                ('ghost_guard','Motion confidence / ghosting reduction',0,100)):
            vars[k]=tk.DoubleVar(value=cfg[k])
            tk.Scale(win,label=label,from_=lo,to=hi,orient='horizontal',variable=vars[k],resolution=1,bg=CARD,fg=TEXT,highlightthickness=0).pack(fill='x',padx=18)
        self._label(win,'Motion estimation quality',9,MUTED).pack(anchor='w',padx=18,pady=(4,0))
        vars['quality']=tk.StringVar(value=cfg['quality'])
        ttk.Combobox(win,textvariable=vars['quality'],values=('Fast','Balanced','High','Ultra'),state='readonly').pack(fill='x',padx=18)
        def load(*args):
            if preset.get()!='Custom':
                for key,value in engine.VECTOR_MOTION_PRESETS[preset.get()].items():vars[key].set(value)
        preset.trace_add('write',load)
        def apply():
            try:
                result=engine.vector_motion_validate({k:v.get() for k,v in vars.items()})
                self._snapshot();self.project.vector_motion=result
                self._refresh_all()
                self.status_var.set('Vector motion saved • '+('enabled for Editor HQ export' if engine.vector_motion_active(self.project) else 'disabled'))
                win.destroy()
            except Exception as exc:messagebox.showerror('Vector Motion Blur',str(exc),parent=win)
        self._button(win,'APPLY MOTION SETTINGS',apply,True).pack(fill='x',padx=18,pady=(12,4))
        self._label(win,'Test with Quality Lab → Export edited timeline → 3s sample.',9,MUTED).pack(anchor='w',padx=18)

    def open_visual_fx(self):
        idx,clip,local=self.project.clip_at(self.playhead)
        if clip is None and self.project.clips:
            idx=max(0,min(self.selected,len(self.project.clips)-1))
            clip=self.project.clips[idx];local=0.
        if clip is None:
            messagebox.showinfo('Visual FX','Add a video or image first.',parent=self);return
        if self.playing:self.toggle_play()
        existing=getattr(self,'_visual_fx_window',None)
        if existing is not None and existing.winfo_exists():existing.lift();return
        import io
        win=tk.Toplevel(self);self._visual_fx_window=win
        win.title('Cazy Visual FX Engine • Video Track');win.configure(bg=BG)
        win.geometry('1100x820');win.minsize(850,680);win.transient(self)
        stack=copy.deepcopy(getattr(self.project,'_cazy_visual_fx',[]))
        left=tk.Frame(win,bg=CARD);left.pack(side='left',fill='y',padx=10,pady=10)
        right=tk.Frame(win,bg=CARD);right.pack(side='left',fill='both',expand=True,padx=(0,10),pady=10)
        self._label(left,'EFFECT STACK • VIDEO TRACK',11,ACCENT2,True).pack(anchor='w',padx=10,pady=8)
        profiles=list(quality_engine.VISUAL_FX_PROFILES)
        preset=tk.StringVar(value='Custom' if stack else 'Off / Original')
        preset_desc=tk.StringVar(value='Current project effects.' if stack else quality_engine.VISUAL_FX_PROFILES['Off / Original'][0])
        self._label(left,'QUICK PROFILES',10,ACCENT2,True).pack(anchor='w',padx=10,pady=(2,4))
        preset_box=ttk.Combobox(left,textvariable=preset,values=profiles+['Custom'],state='readonly',width=32)
        preset_box.pack(fill='x',padx=10)
        tk.Label(left,textvariable=preset_desc,bg=CARD,fg=MUTED,wraplength=300,justify='left',anchor='w').pack(fill='x',padx=10,pady=4)
        self._label(left,'ADD INDIVIDUAL EFFECT',9,MUTED).pack(anchor='w',padx=10,pady=(6,2))
        choice=tk.StringVar(value=quality_engine.VISUAL_FX_NAMES[0])
        ttk.Combobox(left,textvariable=choice,values=quality_engine.VISUAL_FX_NAMES,state='readonly',width=32).pack(fill='x',padx=10)
        listing=tk.Listbox(left,bg=CARD2,fg=TEXT,selectbackground=ACCENT,selectforeground=BG,
                           height=9,width=34,exportselection=False)
        listing.pack(fill='x',padx=10,pady=8)
        props=tk.Frame(left,bg=CARD);props.pack(fill='x',padx=10,pady=5)
        state={'selected':-1,'serial':0,'busy':False,'pending':False,'timer':None,'poll':None,'closed':False,'loading':False}
        results=queue.Queue();images={'a':None,'b':None,'tk':None}
        status=tk.StringVar(value='Loading source frame…')
        self._label(right,'LIVE A/B • CURRENT FRAME',11,ACCENT2,True).pack(anchor='w',padx=12,pady=10)
        preview=tk.Label(right,bg='#070b13',fg=MUTED,text='Preparing preview')
        preview.pack(fill='both',expand=True,padx=10,pady=4)
        split=tk.DoubleVar(value=.5)
        full_frame=tk.BooleanVar(value=False)
        def paint():
            if images['a'] is None or images['b'] is None:return
            a=images['a'];b=images['b'];cut=round(a.width*split.get())
            merged=b.copy();merged.paste(a.crop((0,0,cut,a.height)),(0,0))
            draw=ImageDraw.Draw(merged);draw.line((cut,0,cut,merged.height),fill='#ffffff',width=2)
            merged.thumbnail((max(150,preview.winfo_width()-6),max(100,preview.winfo_height()-6)),Image.Resampling.BILINEAR)
            images['tk']=ImageTk.PhotoImage(merged);preview.configure(image=images['tk'],text='')
        preview.bind('<Configure>',lambda e:paint())
        self._label(right,'Original ← drag divider → Enhanced',9,MUTED).pack(anchor='w',padx=12)
        tk.Scale(right,from_=0,to=1,resolution=.01,orient='horizontal',variable=split,
                 showvalue=0,command=lambda _:paint(),bg=CARD,fg=TEXT,highlightthickness=0).pack(fill='x',padx=12)
        tk.Label(right,textvariable=status,bg=CARD,fg=MUTED,wraplength=580,justify='left').pack(fill='x',padx=12,pady=6)
        source_path=clip.path;source_time=clip.start+local*clip.speed if clip.kind=='video' else 0.
        # Keep preview aspect ratio the same as the project, bounded for responsiveness.
        factor=min(1.,680/max(1,self.project.width),420/max(1,self.project.height))
        pw=max(2,int(self.project.width*factor)//2*2);ph=max(2,int(self.project.height*factor)//2*2)
        def start_preview():
            state['timer']=None
            if state['closed']:return
            if state['busy']:state['pending']=True;return
            state['busy']=True;state['pending']=False;seq=state['serial']
            current=copy.deepcopy(stack)
            aw,ah=(self.project.width,self.project.height) if full_frame.get() else (pw,ph)
            status.set('Rendering A/B preview…')
            def worker():
                try:
                    pair=quality_engine.visual_fx_preview(engine.get_ffmpeg(),source_path,source_time,current,aw,ah)
                    results.put((seq,pair,None))
                except Exception as exc:results.put((seq,None,str(exc)))
            threading.Thread(target=worker,daemon=True).start()
        def schedule():
            state['serial']+=1
            if state['timer'] is not None:win.after_cancel(state['timer'])
            state['timer']=win.after(250,start_preview)
        def poll():
            if state['closed']:return
            try:
                seq,pair,error=results.get_nowait();state['busy']=False
                if seq==state['serial']:
                    if error:status.set('Preview: '+error[:700])
                    else:
                        images['a']=Image.open(io.BytesIO(pair[0])).convert('RGB')
                        images['b']=Image.open(io.BytesIO(pair[1])).convert('RGB')
                        paint();status.set('A/B still frame ready. Export uses the same ordered effects at full resolution.')
                if state['pending']:start_preview()
            except queue.Empty:pass
            state['poll']=win.after(100,poll)
        def refresh_list(selected=None):
            listing.delete(0,'end')
            for item in stack:listing.insert('end',('✓ ' if item.get('enabled',True) else '○ ')+item['name']+'  '+str(round(item.get('amount',50)))+'%')
            if selected is not None and 0<=selected<len(stack):
                listing.selection_set(selected);state['selected']=selected
            else:state['selected']=-1
        def mark_custom():
            preset.set('Custom');preset_desc.set('Modified effect stack. Saved with your project.')
        def load_profile(event=None):
            name=preset.get()
            if name=='Custom':
                preset_desc.set('Current custom effect stack.');return
            stack[:]=quality_engine.visual_fx_profile(name)
            preset_desc.set(quality_engine.VISUAL_FX_PROFILES[name][0])
            refresh_list(0 if stack else None);show_props();schedule()
        preset_box.bind('<<ComboboxSelected>>',load_profile)
        tk.Checkbutton(right,text='Full-resolution comparison (slower)',variable=full_frame,command=schedule,bg=CARD,fg=TEXT,selectcolor=CARD2,activebackground=CARD).pack(anchor='w',padx=12)
        def selected():
            i=state['selected'];return stack[i] if 0<=i<len(stack) else None
        def show_props():
            for ch in props.winfo_children():ch.destroy()
            item=selected()
            if item is None:return
            enabled=tk.BooleanVar(value=item.get('enabled',True))
            def toggle():
                item['enabled']=enabled.get();mark_custom();refresh_list(state['selected']);schedule()
            tk.Checkbutton(props,text='Enabled',variable=enabled,command=toggle,bg=CARD,fg=TEXT,
                           selectcolor=CARD2,activebackground=CARD).pack(anchor='w')
            def slider(key,label,lo,hi,default):
                self._label(props,label,9,MUTED).pack(anchor='w')
                value=tk.DoubleVar(value=item.get(key,default))
                def change(raw):
                    if item.get(key,default)==float(raw):return
                    item[key]=float(raw);mark_custom()
                    if key=='amount':refresh_list(state['selected'])
                    schedule()
                tk.Scale(props,from_=lo,to=hi,resolution=1,orient='horizontal',variable=value,
                         command=change,bg=CARD,fg=TEXT,highlightthickness=0).pack(fill='x')
            slider('amount','Intensity',0,100,50)
            if item['name']=='RGB Color Curves':
                for key in ('red','green','blue'):slider(key,key.title()+' midtone',-100,100,0)
            if item['name']=='Highlights & Shadows':
                slider('shadows','Shadows',-100,100,20);slider('highlights','Highlights',-100,100,-10)
            if item['name']=='3D LUT Import (.cube)':
                def browse():
                    p=filedialog.askopenfilename(parent=win,filetypes=[('3D LUT','*.cube')])
                    if p:item['lut']=p;mark_custom();show_props();schedule()
                self._button(props,'Choose .cube LUT',browse,small=True).pack(fill='x')
                self._label(props,Path(item.get('lut','')).name or 'No LUT selected',8,MUTED).pack(anchor='w')
            if item['name']=='Cinematic Depth of Field':
                self._label(props,'Center-focus approximation (no AI depth map)',8,MUTED).pack(anchor='w')
        def on_select(event=None):
            sel=listing.curselection()
            if sel:state['selected']=sel[0];show_props()
        listing.bind('<<ListboxSelect>>',on_select)
        def add():
            if len(stack)>=24:return
            item={'name':choice.get(),'amount':50.,'enabled':True}
            if item['name']=='3D LUT Import (.cube)':
                p=filedialog.askopenfilename(parent=win,filetypes=[('3D LUT','*.cube')])
                if not p:return
                item['lut']=p
            stack.append(item);mark_custom();refresh_list(len(stack)-1);show_props();schedule()
        def remove():
            i=state['selected']
            if 0<=i<len(stack):stack.pop(i);mark_custom();refresh_list(min(i,len(stack)-1));show_props();schedule()
        def move(delta):
            i=state['selected'];j=i+delta
            if 0<=i<len(stack) and 0<=j<len(stack):
                stack[i],stack[j]=stack[j],stack[i];mark_custom();refresh_list(j);show_props();schedule()
        buttons=tk.Frame(left,bg=CARD);buttons.pack(fill='x',padx=10)
        for title,callback in [('Add',add),('Remove',remove),('↑',lambda:move(-1)),('↓',lambda:move(1))]:
            self._button(buttons,title,callback,small=True).pack(side='left',padx=2)
        def close():
            state['closed']=True
            for key in ('timer','poll'):
                if state[key] is not None:
                    try:win.after_cancel(state[key])
                    except tk.TclError:pass
            win.destroy()
        def apply():
            try:clean=quality_engine.visual_fx_validate(stack)
            except Exception as exc:messagebox.showerror('Visual FX',str(exc),parent=win);return
            self._snapshot();self.project._cazy_visual_fx=clean
            self._refresh_all();self.status_var.set(f'Visual FX stack saved • {len(clean)} effects on video track')
            close()
        self._button(left,'APPLY FX TO VIDEO TRACK',apply,True).pack(side='bottom',fill='x',padx=10,pady=10)
        self._button(left,'Vector Motion Blur...',self.open_vector_motion,small=True).pack(side='bottom',fill='x',padx=10,pady=3)
        self._button(left,'Cancel',close,small=True).pack(side='bottom',fill='x',padx=10)
        win.protocol('WM_DELETE_WINDOW',close)
        for name in profiles:
            if stack==quality_engine.visual_fx_profile(name):
                preset.set(name);preset_desc.set(quality_engine.VISUAL_FX_PROFILES[name][0]);break
        refresh_list(0 if stack else None);show_props();schedule();poll()

    def _bind_keys(self):
        self.bind_all('<Control-i>',lambda e:self.import_media())
        self.bind_all('<Control-o>',lambda e:self.open_project())
        self.bind_all('<Control-n>',lambda e:self.new_project())
        self.bind_all('<Control-s>',lambda e:self.save_project())
        self.bind_all('<Control-e>',lambda e:self.export_dialog())
        self.bind_all('<Control-z>',lambda e:self.undo() if self._keyboard_edits_allowed() else None)
        self.bind_all('<Control-y>',lambda e:self.redo() if self._keyboard_edits_allowed() else None)
        self.bind_all('<Control-d>',lambda e:self.duplicate_clip())
        self.bind_all('<Control-l>',lambda e:self.open_quality_lab())
        self.bind_all('<Control-b>',lambda e:self.open_autodirector())
        self.bind_all('<Delete>',lambda e:self.remove_clip() if self._keyboard_edits_allowed() else None)
        self.bind_all('<space>',lambda e:self.toggle_play() if self._keyboard_edits_allowed() else None)
        for sequence in ('<KeyPress-s>','<KeyPress-S>'):
            self.timeline.bind(sequence,self._split_shortcut)
            self.preview_label.bind(sequence,self._split_shortcut)
            self.bind_all(sequence,self._split_shortcut)

    def _split_shortcut(self,event):
        # Plain S (including Caps Lock / Shift+S), not Ctrl+S or Alt+S.
        if event.state & (0x4|0x8|0x80|0x20000):return None
        if not self._keyboard_edits_allowed() or self.exporting:return None
        self.split_at_playhead()
        return 'break'

    def _keyboard_edits_allowed(self):
        focus=self.focus_get()
        if self.active_section!='editor':return False
        if focus is not None and focus.winfo_toplevel() is not self:return False
        return not isinstance(focus,(tk.Entry,tk.Text,tk.Spinbox,ttk.Entry,ttk.Combobox,ttk.Spinbox))

    def _snapshot(self):
        self._invalidate_preview_audio()
        self.undo_stack.append(copy.deepcopy(self.project))
        if len(self.undo_stack)>55: self.undo_stack.pop(0)
        self.redo_stack.clear()

    def undo(self):
        if not self.undo_stack: return
        self.redo_stack.append(copy.deepcopy(self.project))
        self.project=self.undo_stack.pop()
        self._refresh_all()
        self.status_var.set('Undid last edit.')

    def redo(self):
        if not self.redo_stack: return
        self.undo_stack.append(copy.deepcopy(self.project))
        self.project=self.redo_stack.pop()
        self._refresh_all()
        self.status_var.set('Redid edit.')

    def _refresh_all(self):
        self._invalidate_monitor_fx()
        self._invalidate_preview_audio()
        if self.project.canvas_mode!='blur':self._canvas_edit=False
        if hasattr(self,'canvas_frame_btn'):
            self.canvas_frame_btn.configure(text='FRAME ON' if self._canvas_edit else 'FRAME')
        self.selected=min(self.selected,len(self.project.clips)-1)
        self.playhead=min(self.playhead,self.project.duration)
        self.dim_label.configure(text=f'PROJECT {self.project.width} × {self.project.height}  •  {self.project.fps} FPS')
        self.res_var.set(f'{self.project.width} × {self.project.height}')
        self.fps_var.set(str(self.project.fps))
        self.quality_var.set(self.project.render_quality)
        if self.project.template_name and self.project.template_name in getattr(self,'_editor_templates',{}):
            self.template_var.set(self.project.template_name)
        self.music_status.configure(text=Path(self.project.music_path).name[:27] if self.project.music_path else 'No background audio')
        self._draw_timeline()
        self._show_inspector()
        self.show_frame()
        self._update_clock()

    def new_project(self):
        if self.project.clips and not messagebox.askyesno('New project','Start a new project? Unsaved changes will be lost.'):
            return
        self.project=engine.Project()
        self._audio_selected=-1
        self._music_selected=-1
        self.project_file=None
        self.selected=-1
        self.playhead=0
        self.media_paths=[]
        self.media_list.delete(0,'end')
        self._close_cached_capture()
        self.undo_stack.clear(); self.redo_stack.clear()
        self._refresh_all()
        self.status_var.set('New Cazy Studio project ready.')

    def import_media(self):
        paths=filedialog.askopenfilenames(title='Import footage, images or audio',
             filetypes=[('Media files','*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.png *.jpg *.jpeg *.webp *.bmp *.mp3 *.wav *.m4a *.flac *.ogg *.aac'),('All files','*.*')])
        if not paths:return
        n=0
        for p in paths:
            if engine.kind_for(p)=='unknown': continue
            if p not in self.media_paths:
                self.media_paths.append(p)
                k=engine.kind_for(p)
                sym={'video':'▣','image':'▧','audio':'♫'}.get(k,'·')
                self.media_list.insert('end',f'{sym}  {Path(p).name[:32]}')
                n+=1
        self.status_var.set(f'Imported {n} media file(s). Double-click one to add it to the timeline.')

    def add_selected_media(self):
        sel=self.media_list.curselection()
        if not sel:
            messagebox.showinfo('Media library','Select a video, image or audio file first.')
            return
        path=self.media_paths[sel[0]]
        if engine.kind_for(path)=='audio':
            self._set_editor_music(path,reset_offset=True)
            return
        try:
            info=engine.probe(path)
            if info.duration<=0: raise ValueError('Media duration is unavailable.')
            self._snapshot()
            clip=engine.Clip(path,info.kind,0,info.duration if info.kind=='video' else 5)
            first_clip=not self.project.clips
            engine.template_apply_clip(clip,self.project.template_clip_defaults)
            self.project.clips.append(clip)
            if first_clip and info.kind=='video' and not self.project.template_name:
                w,h,fps=preview_tools.source_project_format(info.width,info.height,info.fps)
                if self.project.canvas_mode!='blur':
                    self.project.width,self.project.height=w,h
                self.project.fps=fps
            self._music_selected=-1;self._audio_selected=-1
            self.selected=len(self.project.clips)-1
            self.seek(self.project.position_of(self.selected))
            self._refresh_all()
            self.status_var.set('Added to timeline: '+clip.label)
        except Exception as exc:
            messagebox.showerror('Cannot import media',str(exc))

    def _shared_music_folder(self):
        return self.autodirector_view.music_var.get() or str(quality_engine.music_hunter_library_path())

    def choose_editor_music_folder(self):
        self.autodirector_view.choose_music()
        self.status_var.set(self.autodirector_view.status_var.get())

    def open_editor_music_hunter(self):
        # Reuse the actual AutoDirector window and its download callbacks.
        # Both workspaces always point at the same saved music collection.
        self.autodirector_view.open_music_hunter()

    def pick_music(self):
        folder=self._shared_music_folder()
        p=filedialog.askopenfilename(parent=self,title='Choose background music',
               initialdir=folder if Path(folder).is_dir() else str(Path.home()),
               filetypes=[('Audio','*.mp3 *.wav *.m4a *.aac *.flac *.ogg *.opus'),('All files','*.*')])
        if p:self._set_editor_music(p)

    def _set_editor_music(self,p,reset_offset=False):
        p=str(p)
        try:
            length=float(engine.probe(p).duration)
            if not math.isfinite(length) or length<=0:raise ValueError('Audio duration unavailable')
        except Exception as exc:
            messagebox.showerror('Music import',str(exc),parent=self);return
        self._snapshot()
        self.project.music_path=p
        self.project.music_offset=0.0
        self.project._cazy_music_segments=[{'path':p,'position':0.,'start':0.,'duration':length,'volume':float(self.project.music_volume),'fade_in':0.,'fade_out':0.}]
        self._music_selected=0;self._audio_selected=-1
        self.selected=-1
        if p not in self.media_paths:
            self.media_paths.append(p)
            self.media_list.insert('end','♫  '+Path(p).name[:32])
        self._refresh_all()
        self.status_var.set('Background music: '+Path(p).name)

    def pick_random_music(self):
        view=self.autodirector_view
        folder=self._shared_music_folder()
        try:
            song=_editor_choose_random_track(folder,self.project.music_path,
                view.state.get('recent_music',''),view.avoid_var.get())
        except ValueError as exc:
            messagebox.showinfo('Random music',str(exc)+
                '\n\nChoose Shared Music Folder or use Music Hunter to add tracks.',parent=self)
            return
        old_folder=view.music_var.get()
        old_recent=view.state.get('recent_music','')
        view.music_var.set(folder)
        view.state['recent_music']=song
        if not view.save():
            view.music_var.set(old_folder)
            view.state['music_folder']=old_folder
            view.state['recent_music']=old_recent
            return
        self._set_editor_music(song,reset_offset=True)
        view.refresh()

    def _inspector_entry(self, parent, label, value, row, width=18):
        self._label(parent,label,9,MUTED).grid(row=row,column=0,sticky='w',pady=7)
        v=tk.StringVar(value=str(value))
        entry=ttk.Entry(parent,textvariable=v,style='Field.TEntry',width=width)
        entry.grid(row=row,column=1,sticky='ew',padx=(10,0),pady=7)
        return v

    def _show_inspector(self):
        for ch in self.inspect_content.winfo_children():ch.destroy()
        self.inspect_content.grid_columnconfigure(1,weight=1)
        if getattr(self,'_audio_selected',-1)>=0:
            if self._audio_selected<len(self._detached_audio()):
                self._music_inspector();return
            self._audio_selected=-1
        if getattr(self,'_music_selected',-1)>=0:
            segments=self._music_segments()
            if self._music_selected<len(segments):
                self._music_inspector()
                return
            self._music_selected=-1
        if self.selected < 0 or self.selected>=len(self.project.clips):
            self._label(self.inspect_content,'No clip selected',11,MUTED).pack(anchor='w',pady=14)
            self._label(self.inspect_content,'Tip: double-click media to add it,\nthen click a clip on the timeline.',9,MUTED).pack(anchor='w')
            ttk.Separator(self.inspect_content,orient='horizontal').pack(fill='x',pady=22)
            self._music_inspector()
            return
        clip=self.project.clips[self.selected]
        self._label(self.inspect_content,clip.label[:31],10,TEXT,True).grid(row=0,column=0,columnspan=2,sticky='w',pady=(0,16))
        self.start_var=self._inspector_entry(self.inspect_content,'Trim in (s)',f'{clip.start:.3f}',1)
        self.end_var=self._inspector_entry(self.inspect_content,'Trim out (s)',f'{clip.end:.3f}',2)
        self.speed_var=self._inspector_entry(self.inspect_content,'Speed',f'{clip.speed:.2f}',3)
        self.volume_var=self._inspector_entry(self.inspect_content,'Volume',f'{clip.volume:.2f}',4)
        self._label(self.inspect_content,'Caption',9,MUTED).grid(row=5,column=0,sticky='w',pady=(12,4))
        self._button(self.inspect_content,'PASTE',self._paste_caption,small=True).grid(row=5,column=1,sticky='e',pady=(12,4))
        self.caption_box=tk.Text(self.inspect_content,height=4,bg=CARD2,fg=TEXT,insertbackground=TEXT,
                                 relief='flat',font=('Segoe UI',10),wrap='word',highlightthickness=1,
                                 highlightbackground=BORDER,undo=True,autoseparators=True)
        self._bind_caption_clipboard(self.caption_box)
        self.caption_box.grid(row=6,column=0,columnspan=2,sticky='ew')
        self.caption_box.insert('1.0',clip.caption)
        self.caption_box.edit_reset()
        self._button(self.inspect_content,'APPLY CLIP CHANGES',self.apply_inspector,True).grid(row=7,column=0,columnspan=2,sticky='ew',pady=(17,7))
        self._label(self.inspect_content,'Text size (%)',9,MUTED).grid(row=8,column=0,sticky='w',pady=4)
        self.caption_size_var=tk.StringVar(value=f'{engine.caption_scale_value(clip.caption_scale)*100:g}')
        ttk.Spinbox(self.inspect_content,from_=25,to=400,increment=10,width=8,textvariable=self.caption_size_var).grid(row=8,column=1,sticky='e',pady=4)
        self._label(self.inspect_content,'Drag text to move; drag a corner to resize.',9,MUTED).grid(row=9,column=0,columnspan=2,sticky='w',pady=2)
        ttk.Separator(self.inspect_content,orient='horizontal').grid(row=10,column=0,columnspan=2,sticky='ew',pady=22)
        self._label(self.inspect_content,'TIMELINE CLIP',9,ACCENT2,True).grid(row=11,column=0,columnspan=2,sticky='w')
        self._label(self.inspect_content,f'Duration: {engine.fmt_time(clip.duration)}',10,MUTED).grid(row=12,column=0,columnspan=2,sticky='w',pady=6)
        self._label(self.inspect_content,f'Position: {engine.fmt_time(self.project.position_of(self.selected))}',10,MUTED).grid(row=13,column=0,columnspan=2,sticky='w')
        if clip.kind=='video':
            self._button(self.inspect_content,'AUTO SLOW-MO (60 FPS)',self.natural_slow_motion,small=True).grid(row=14,column=0,columnspan=2,sticky='ew',pady=(17,6))
            try:
                source_fps=engine.probe(clip.path).fps
                self._label(self.inspect_content,f'Source: {source_fps:.1f} FPS',9,MUTED).grid(row=15,column=0,columnspan=2,sticky='w')
            except Exception:pass


    def _paste_caption(self,event=None):
        box=event.widget if event is not None else self.caption_box
        # Request Unicode explicitly when available, then use Tk's platform default.
        try:
            data=box.clipboard_get(type='UTF8_STRING')
        except tk.TclError:
            try:data=box.clipboard_get()
            except tk.TclError:
                self.status_var.set('Clipboard has no readable text. Copy text and try again.')
                return 'break'
        if not data:return 'break'
        data=data.replace('\r\n','\n').replace('\r','\n')
        box.focus_set()
        box.edit_separator()
        if box.tag_ranges('sel'):box.delete('sel.first','sel.last')
        box.insert('insert',data)
        box.edit_separator()
        box.see('insert')
        self.status_var.set('Caption pasted. Click Apply Clip Changes to update preview.')
        return 'break'

    def _caption_keypress(self,event):
        # Physical V also works with an Arabic keyboard layout on Windows.
        if event.keysym.lower()=='v' or (os.name=='nt' and event.keycode==86):
            return self._paste_caption(event)

    def _caption_context_menu(self,event):
        box=event.widget
        box.focus_set()
        menu=getattr(box,'_caption_menu',None)
        if menu is None:
            menu=box._caption_menu=tk.Menu(box,tearoff=False)
            menu.add_command(label='Cut',command=lambda:box.event_generate('<<Cut>>'))
            menu.add_command(label='Copy',command=lambda:box.event_generate('<<Copy>>'))
            menu.add_command(label='Paste',command=lambda:self._paste_caption())
            menu.add_separator()
            menu.add_command(label='Select all',command=lambda:box.tag_add('sel','1.0','end-1c'))
        try:menu.tk_popup(event.x_root,event.y_root)
        finally:menu.grab_release()
        return 'break'

    def _bind_caption_clipboard(self,box):
        for sequence in ('<Control-v>','<Control-V>','<Shift-Insert>','<<Paste>>'):
            box.bind(sequence,self._paste_caption)
        box.bind('<Control-KeyPress>',self._caption_keypress)
        box.bind('<Button-3>',self._caption_context_menu)

    def _music_segments(self):
        segments=getattr(self.project,'_cazy_music_segments',None)
        if segments is None:
            if not self.project.music_path:return []
            try: length=float(engine.probe(self.project.music_path).duration)
            except Exception: length=max(.01,self.project.duration-self.project.music_offset)
            segments=[{'path':self.project.music_path,'position':float(self.project.music_offset),
                       'start':0.,'duration':length,'volume':float(self.project.music_volume),
                       'fade_in':0.,'fade_out':0.}]
            self.project._cazy_music_segments=segments
        return segments

    def _music_inspector(self):
        detached=getattr(self,'_audio_selected',-1)>=0
        segments=self._detached_audio() if detached else self._music_segments()
        self._label(self.inspect_content,'GAMEPLAY AUDIO' if detached else 'MUSIC CLIP',10,ACCENT2,True).pack(anchor='w')
        self._button(self.inspect_content,'Choose Audio',self.pick_music,small=True).pack(anchor='w')
        self._button(self.inspect_content,'Random Shared Song',self.pick_random_music,small=True).pack(anchor='w',pady=3)
        self._button(self.inspect_content,'Music Hunter',self.open_editor_music_hunter,small=True).pack(anchor='w')
        if not segments:return
        idx=getattr(self,'_audio_selected' if detached else '_music_selected',-1)
        if not 0<=idx<len(segments):idx=0
        item=segments[idx]
        if detached:self._audio_selected=idx
        else:self._music_selected=idx
        self._label(self.inspect_content,Path(item['path']).name[:35],9,MUTED).pack(anchor='w',pady=8)
        self._music_vars={}
        for key,label in [('position','Timeline position (s)'),('start','Source trim in (s)'),('duration','Duration (s)'),('volume','Volume (0–2; 0 = mute)'),('fade_in','Fade in (s)'),('fade_out','Fade out (s)')]:
            self._label(self.inspect_content,label,9,MUTED).pack(anchor='w')
            v=tk.StringVar(value=f"{item[key]:.3f}")
            self._music_vars[key]=v
            ttk.Entry(self.inspect_content,textvariable=v,style='Field.TEntry').pack(fill='x',pady=2)
        self._button(self.inspect_content,'Apply Music Settings',self.apply_music,small=True).pack(fill='x',pady=5)
        self._button(self.inspect_content,'Split at Playhead',self.split_at_playhead,small=True).pack(fill='x',pady=3)
        self._button(self.inspect_content,'Remove Audio Clip',self.remove_music,small=True).pack(fill='x')
        if detached:self._button(self.inspect_content,'Relink to Video',self._relink_game_audio,small=True).pack(fill='x',pady=3)

    def apply_music(self):
        try:
            items,idx=self._selected_audio_items();item=items[idx]
            vals={k:float(v.get()) for k,v in self._music_vars.items()}
            if not all(math.isfinite(x) for x in vals.values()) or any(x<0 for x in vals.values()) or not 0<=vals['volume']<=2 or vals['duration']<.01:
                raise ValueError('Invalid music settings.')
            if vals['start']+vals['duration']*item.get('speed',1.)>engine.probe(item['path']).duration+.02:
                raise ValueError('Music trim exceeds source duration.')
            if vals['fade_in']+vals['fade_out']>vals['duration']:
                raise ValueError('Fades exceed clip duration.')
            self._snapshot();item.update(vals);self._refresh_all()
            self.status_var.set('Music settings applied.')
        except Exception as exc:messagebox.showerror('Music settings',str(exc))

    def remove_music(self):
        detached=getattr(self,'_audio_selected',-1)>=0
        segments,idx=self._selected_audio_items()
        if not 0<=idx<len(segments):return
        self._snapshot();segments.pop(idx)
        self._audio_selected=-1;self._music_selected=-1
        if not detached:self.project.music_path=segments[0]['path'] if segments else ''
        self._refresh_all()

    def natural_slow_motion(self):
        if self.selected<0:return
        clip=self.project.clips[self.selected]
        if clip.kind!='video':return
        try:
            fps=engine.probe(clip.path).fps
            if fps<=60:raise ValueError('This source is 60 FPS or lower. Use a 120/240 FPS recording for true captured-frame slow motion.')
            speed=60/fps
            if not .10<=speed<=4:raise ValueError('Source FPS is outside this editor speed range.')
            self._snapshot()
            clip.speed=speed
            self._refresh_all()
            self.status_var.set(f'Natural slow motion: {fps:.0f} FPS source → 60 FPS at {speed:.3f}× speed. Export at 60 FPS.')
        except Exception as exc:messagebox.showerror('Natural slow motion',str(exc))

    def apply_inspector(self):
        if self.selected<0:return
        c=self.project.clips[self.selected]
        try:
            start=float(self.start_var.get());end=float(self.end_var.get())
            speed=float(self.speed_var.get());vol=float(self.volume_var.get())
            info=engine.probe(c.path)
            if c.kind=='video' and end > info.duration+0.02:
                raise ValueError(f'Trim out cannot exceed source duration {info.duration:.2f}s.')
            trial=copy.deepcopy(c)
            trial.start,trial.end,trial.speed,trial.volume=start,end,speed,vol
            trial.caption=self.caption_box.get('1.0','end-1c').strip()
            size=float(self.caption_size_var.get())
            if not 25<=size<=400:raise ValueError('Text size must be between 25% and 400%.')
            trial.caption_scale=size/100
            trial.validate()
            self._snapshot()
            self.project.clips[self.selected]=trial
            self._refresh_all()
            self.status_var.set('Clip changes applied.')
        except Exception as exc:messagebox.showerror('Invalid clip settings',str(exc))

    def remove_clip(self):
        if getattr(self,'_music_selected',-1)>=0 or getattr(self,'_audio_selected',-1)>=0:
            self.remove_music();return
        if self.selected < 0 or self.selected >= len(self.project.clips): return
        self._snapshot();self.project.clips.pop(self.selected)
        self.selected=min(self.selected,len(self.project.clips)-1)
        self.playhead=min(self.playhead,self.project.duration)
        self._refresh_all()
        self.status_var.set('Removed selected clip.')

    def duplicate_clip(self):
        if self.selected<0:return
        self._snapshot()
        duplicate=copy.deepcopy(self.project.clips[self.selected])
        if getattr(duplicate,'_cazy_audio_detached',False):duplicate._cazy_audio_detached=False
        self.project.clips.insert(self.selected+1,duplicate)
        self.selected+=1;self._refresh_all()

    def move_clip(self,direction):
        j=self.selected+direction
        if self.selected<0 or j<0 or j>=len(self.project.clips):return
        self._snapshot()
        self.project.clips[j],self.project.clips[self.selected]=self.project.clips[self.selected],self.project.clips[j]
        self.selected=j;self._refresh_all()

    def split_at_playhead(self):
        if self.exporting:return
        if self.playing:self.toggle_play()
        detached=getattr(self,'_audio_selected',-1)>=0
        segments,mi=self._selected_audio_items()
        if mi>=0:
            if mi>=len(segments):
                self._audio_selected=self._music_selected=-1
                return self.split_at_playhead()
            item=segments[mi];cut=self.playhead-item['position']
            if not .01<cut<item['duration']-.01:
                # A stale audio selection must not swallow a valid video split.
                self._audio_selected=self._music_selected=-1
                return self.split_at_playhead()
            self._snapshot()
            right=dict(item,position=item['position']+cut,start=item['start']+cut*item.get('speed',1.),duration=item['duration']-cut,fade_in=0.)
            item['duration']=cut;item['fade_out']=0.
            item['fade_in']=min(item['fade_in'],cut)
            right['fade_out']=min(right['fade_out'],right['duration'])
            segments.insert(mi+1,right)
            if detached:self._audio_selected=mi+1
            else:self._music_selected=mi+1
            self._refresh_all();return
        idx, c,local=self.project.clip_at(self.playhead)
        if c is None:
            self.status_var.set('Add a clip and move the playhead inside it to split.');return
        if engine.split_source_position(self.project,idx,self.playhead) is None:
            self.status_var.set('Move the playhead farther inside a clip to split.');return
        self._snapshot()
        detached_link=getattr(c,'_cazy_audio_detached',False)
        if engine.split_clip(self.project,idx,self.playhead):
            if detached_link:
                for part in self.project.clips[idx:idx+2]:part._cazy_audio_detached=detached_link
            self.selected=idx+1;self._refresh_all();self.status_var.set('Split at playhead.')
        else:
            self.undo_stack.pop()
            self.status_var.set('Move the playhead inside a clip to split.')

    def _detached_audio(self):
        items=getattr(self.project,'_cazy_detached_audio',None)
        if items is None:items=self.project._cazy_detached_audio=[]
        return items

    def _unlink_game_audio(self):
        i=self.selected
        if not 0<=i<len(self.project.clips):return
        clip=self.project.clips[i]
        if clip.kind!='video' or not self._has_game_audio(clip) or getattr(clip,'_cazy_audio_detached',False):return
        self._snapshot()
        import uuid
        link=uuid.uuid4().hex
        clip._cazy_audio_detached=link
        self._detached_audio().append({'path':clip.path,'position':self.project.position_of(i),
            'start':clip.start,'duration':clip.duration,'speed':clip.speed,'volume':clip.volume,
            'fade_in':0.,'fade_out':0.,'link':link})
        self._audio_selected=len(self._detached_audio())-1
        self.selected=-1;self._music_selected=-1
        self._refresh_all()

    def _relink_game_audio(self):
        idx=getattr(self,'_audio_selected',-1)
        items=self._detached_audio()
        if not 0<=idx<len(items):return
        item=items[idx]
        matches=[c for c in self.project.clips if getattr(c,'_cazy_audio_detached',False)==item.get('link')]
        if not matches:
            messagebox.showinfo('Link audio','Original video clip is no longer available.');return
        self._snapshot()
        for clip in matches:clip._cazy_audio_detached=False
        items[:]=[m for m in items if m.get('link')!=item.get('link')]
        self._audio_selected=-1;self._refresh_all()

    def _selected_audio_items(self):
        if getattr(self,'_audio_selected',-1)>=0:return self._detached_audio(),self._audio_selected
        return self._music_segments(),getattr(self,'_music_selected',-1)

    def _poll_waveforms(self):
        dirty=False
        while True:
            try:key,peaks=self._wave_results.get_nowait()
            except queue.Empty:break
            self._wave_pending.discard(key)
            if len(self._wave_cache)>=128:self._wave_cache.pop(next(iter(self._wave_cache)))
            self._wave_cache[key]=peaks;dirty=True
        if dirty:self._draw_timeline()
        self._wave_poll=self.after(250,self._poll_waveforms)

    def _draw_audio_wave(self,path,start,duration,left,right,top,bottom):
        if right-left<25 or bottom-top<12 or not 0<duration<=180:return
        key=(str(path),round(float(start),3),round(float(duration),3))
        peaks=self._wave_cache.get(key)
        if peaks is None:
            if key in self._wave_pending or len(self._wave_pending)>=2:return
            self._wave_pending.add(key)
            def work():
                result=[]
                try:
                    ff=engine.get_ffmpeg()
                    result=_editor_wave_peaks(ff,key[0],key[1],key[2])
                except Exception:pass
                self._wave_results.put((key,result))
            threading.Thread(target=work,daemon=True).start()
            return
        if not peaks:return
        center=(top+bottom)/2;half=(bottom-top)/2
        n=min(len(peaks),max(1,int((right-left)/3)))
        for i in range(n):
            v=max(peaks[i*len(peaks)//n:(i+1)*len(peaks)//n],default=0.)
            x=left+(i+.5)*(right-left)/n
            amp=min(half,half*v*2.5)
            self.timeline.create_line(x,center-amp,x,center+amp,fill='#9fc7dc')

    def _has_game_audio(self,clip):
        cache=getattr(self,'_game_audio_cache',None)
        if cache is None:cache=self._game_audio_cache={}
        if clip.path not in cache:
            try:cache[clip.path]=bool(engine.probe(clip.path).has_audio)
            except Exception:cache[clip.path]=False
        return cache[clip.path]

    def _timeline_params(self):
        width=max(560,self.timeline.winfo_width())
        pps=(width-40)/max(self.project.duration,15.)*self.zoom.get()
        return 8.,pps

    def _draw_timeline(self):
        if not hasattr(self,'timeline'):return
        canvas=self.timeline
        c=canvas
        c.delete('all')
        t0,pps=self._timeline_params()
        music_end=max((m['position']+m['duration'] for m in self._music_segments()+self._detached_audio()),default=0.)
        w=max(c.winfo_width(),int(t0 + max(self.project.duration,music_end,15)*pps+50))
        rows=self._track_rows()
        (va,vb),(ga,gb),(ma,mb)=rows
        height=int(mb+6)
        c.configure(scrollregion=(0,0,w,height))
        c.create_rectangle(0,0,w,height,fill='#0c1423',outline='')
        hdr=self.track_header;hdr.delete('all')
        settings=self._track_settings()
        for i,(y1,y2) in enumerate(rows):
            name=('video','gameplay','music')[i];label=('VIDEO','GAME AUDIO','MUSIC')[i]
            hdr.create_rectangle(0,y1,109,y2,fill=CARD,outline=BORDER)
            hdr.create_text(5,y1+9,text=label,anchor='w',fill=ACCENT2,font=('Segoe UI',8,'bold'))
            for x1,x2,label in ((3,33,'M'),(37,70,'Vol'),(74,106,'FX')):
                active=label=='M' and settings[name]['mute']
                hdr.create_rectangle(x1,y1+19,x2,min(y2-3,y1+39),fill=RED if active else CARD2,outline=BORDER)
                hdr.create_text((x1+x2)/2,min(y2-11,y1+29),text=label,fill=TEXT,font=('Segoe UI',8))
            if i<2:hdr.create_line(0,y2,109,y2,fill=ACCENT,width=2)
        for y1,y2 in rows:c.create_rectangle(0,y1,w-6,y2,fill='#111a2c',outline='#30435d')
        total=max(15,self.project.duration,music_end)
        if total<40:step=5
        elif total<120:step=10
        elif total<360:step=30
        else:step=60
        for s in range(0,int(total)+step,step):
            x=t0+s*pps
            c.create_line(x,23,x,height-3,fill='#223148')
            c.create_text(x+4,9,text=engine.fmt_time(s)[:-3],anchor='nw',fill=MUTED,font=('Consolas',9))
        x=t0
        for i,clip in enumerate(self.project.clips):
            cw=max(2,clip.duration*pps)
            selected=(i==self.selected)
            col='#7051b8' if selected else ('#3a6593' if clip.kind=='video' else '#427e6d')
            c.create_rectangle(x+1,va+3,x+cw-1,vb-3,fill=col,outline=ACCENT if selected else '#516d88',width=2 if selected else 1)
            if cw>40:
                name=clip.label[:max(2,int(cw/8))]
                c.create_text(x+8,va+13,anchor='w',text=name,fill='#f1f5ff',font=('Segoe UI',10,'bold'))
            if cw>80:
                c.create_text(x+8,min(vb-9,va+33),anchor='w',text=f'{clip.duration:.1f}s  •  {clip.speed:g}×',fill='#c6d4ec',font=('Segoe UI',9))
            if clip.kind=='video' and self._has_game_audio(clip) and not getattr(clip,'_cazy_audio_detached',False):
                c.create_rectangle(x+1,ga+3,x+cw-1,gb-3,fill='#31577b',outline=ACCENT if selected else '#6b99be')
                if cw>45:c.create_text(x+6,ga+11,text='Linked audio',anchor='w',fill=TEXT,font=('Segoe UI',8))
                self._draw_audio_wave(clip.path,clip.start,clip.end-clip.start,x+3,x+cw-3,ga+20,gb-5)
            x+=cw
        for i,item in enumerate(self._detached_audio()):
            mx=t0+item['position']*pps;ex=mx+item['duration']*pps
            active=i==getattr(self,'_audio_selected',-1)
            c.create_rectangle(mx,ga+3,ex,gb-3,fill='#426b9b',outline=ACCENT if active else '#8bb9ee',width=2 if active else 1)
            if ex-mx>45:c.create_text(mx+5,ga+11,text='Unlinked audio',anchor='w',fill=TEXT,font=('Segoe UI',8))
            self._draw_audio_wave(item['path'],item['start'],item['duration']*item.get('speed',1.),mx+3,ex-3,ga+20,gb-5)
        for i,item in enumerate(self._music_segments()):
            mx=t0+item['position']*pps
            ex=mx+item['duration']*pps
            active=i==getattr(self,'_music_selected',-1)
            c.create_rectangle(mx,ma+3,ex,mb-3,fill='#247c70' if active else '#1b655d',outline='#6ce3c2',width=2 if active else 1)
            if ex-mx>45:
                c.create_text(mx+5,ma+12,text=('♫ '+Path(item['path']).name)[:max(3,int((ex-mx)/8))],fill='#d6fff2',anchor='w',font=('Segoe UI',9))
            self._draw_audio_wave(item['path'],item['start'],item['duration'],mx+3,ex-3,ma+22,mb-5)
        px=t0+self.playhead*pps
        c.create_line(px,24,px,height-3,fill=YELLOW,width=2,tags=('playhead',))
        c.create_polygon(px-7,23,px+7,23,px,36,fill=YELLOW,outline='',tags=('playhead',))

    def _update_timeline_playhead(self):
        if not hasattr(self,'timeline'):return
        t0,pps=self._timeline_params()
        px=t0+self.playhead*pps
        c=self.timeline
        ids=c.find_withtag('playhead')
        if len(ids)>=2:
            c.coords(ids[0],px,24,px,self._track_rows()[-1][1])
            c.coords(ids[1],px-7,23,px+7,23,px,36)

    def _time_at_canvas_x(self,x):
        t0,pps=self._timeline_params()
        return max(0,min(self.project.duration,(self.timeline.canvasx(x)-t0)/pps))

    def _timeline_click(self,event):
        # Tk canvases do not automatically take keyboard focus from Entry/Text.
        self.timeline.focus_set()
        self._timeline_edit=None
        t0,pps=self._timeline_params()
        x=self.timeline.canvasx(event.x)
        t=max(0.,(x-t0)/pps)
        (va,vb),(ga,gb),(ma,mb)=self._track_rows()
        self._audio_selected=-1
        if ga<=event.y<=gb:
            for i,item in reversed(list(enumerate(self._detached_audio()))):
                left=t0+item['position']*pps;right=left+item['duration']*pps
                if left-2<=x<=right+2:
                    self.selected=-1;self._music_selected=-1;self._audio_selected=i
                    mode='left' if abs(x-left)<=7 else 'right' if abs(x-right)<=7 else 'move'
                    self._timeline_edit=('audio',i,mode,x,pps,dict(item),False)
                    self.seek(min(t,self.project.duration));self._show_inspector();self._draw_timeline();return
        if ma<=event.y<=mb:
            self.selected=-1
            self._music_selected=-1
            for i,item in reversed(list(enumerate(self._music_segments()))):
                left=t0+item['position']*pps;right=left+item['duration']*pps
                if left-2<=x<=right+2:
                    self._music_selected=i
                    mode='left' if abs(x-left)<=7 else 'right' if abs(x-right)<=7 else 'move'
                    self._timeline_edit=('music',i,mode,x,pps,dict(item),False)
                    break
            self.seek(min(t,self.project.duration));self._show_inspector();self._draw_timeline()
            return
        self._music_selected=-1
        if va<=event.y<=vb or ga<=event.y<=gb:
            idx,clip,_=self.project.clip_at(min(t,self.project.duration))
            if va<=event.y<=vb and event.state & 0x4:
                for i,c in enumerate(self.project.clips):
                    left=t0+self.project.position_of(i)*pps
                    right=left+c.duration*pps
                    if c.kind=='video' and abs(x-right)<=8:
                        idx=i;clip=c
                        self._timeline_edit=('speed',i,'speed',x,pps,(c.duration,c.speed),False)
                        break
            self.selected=idx
            self.seek(min(t,self.project.duration));self._show_inspector();self._draw_timeline()
        else:
            self.seek(min(t,self.project.duration))

    def _timeline_drag(self,event):
        edit=getattr(self,'_timeline_edit',None)
        if not edit:
            self.seek(self._time_at_canvas_x(event.x));return
        kind,i,mode,x,pps,original,changed=edit
        delta=(self.timeline.canvasx(event.x)-x)/pps
        if not changed:
            if abs(delta)*pps<3:return
            self._snapshot()
            self._timeline_edit=(*edit[:-1],True)
        if kind=='speed':
            clip=self.project.clips[i]
            duration,speed=original
            clip.speed=max(.1,min(4.,duration*speed/max(.001,duration+delta)))
            self.status_var.set(f'Rate stretch: {clip.speed:.3f}×  |  {clip.duration:.2f}s')
        else:
            item=(self._detached_audio() if kind=='audio' else self._music_segments())[i]
            speed=original.get('speed',1.)
            if mode=='move':item['position']=max(0.,original['position']+delta)
            elif mode=='left':
                shift=max(-min(original['position'],original['start']/speed),min(original['duration']-.01,delta))
                item.update(position=original['position']+shift,start=original['start']+shift*speed,duration=original['duration']-shift)
            else:
                try:limit=(engine.probe(item['path']).duration-original['start'])/speed
                except Exception:limit=original['duration']
                item['duration']=max(.01,min(limit,original['duration']+delta))
            item['fade_in']=min(original['fade_in'],item['duration'])
            item['fade_out']=min(original['fade_out'],max(0.,item['duration']-item['fade_in']))
        self._draw_timeline()

    def _timeline_release(self,event):
        edit=getattr(self,'_timeline_edit',None)
        self._timeline_edit=None
        if edit and edit[-1]:self._refresh_all()

    def _right_click_timeline(self,event):
        self._timeline_click(event)
        self._timeline_edit=None
        menu=tk.Menu(self,tearoff=0)
        menu.add_command(label='Split at Playhead',command=self.split_at_playhead)
        if getattr(self,'_audio_selected',-1)>=0:
            menu.add_command(label='Relink to Video',command=self._relink_game_audio)
            menu.add_command(label='Remove Audio Clip',command=self.remove_music)
        elif self._track_rows()[1][0]<=event.y<=self._track_rows()[1][1]:
            menu.add_command(label='Unlink Gameplay Audio',command=self._unlink_game_audio)
        elif self._track_rows()[2][0]<=event.y<=self._track_rows()[2][1]:
            menu.add_command(label='Remove Music Clip',command=self.remove_music)
        else:
            menu.add_command(label='Duplicate Clip',command=self.duplicate_clip)
            menu.add_command(label='Remove Clip',command=self.remove_clip)
        menu.tk_popup(event.x_root,event.y_root)

    def _change_preview_fps(self,event=None):
        try:
            value=int(self.preview_fps_var.get())
            if value not in (30,60,120):raise ValueError()
            self.preview_target=value
            self.frame_last=0.0
            self.preview_count=0
            self.preview_stats_from=time.monotonic()
            self.preview_fps_stats.configure(text=f'target {value} | actual --')
            self.status_var.set(f'Preview target set to {value} FPS (independent of source/export FPS).')
        except ValueError:
            self.preview_fps_var.set(str(self.preview_target))

    def _change_preview_quality(self,event=None):
        quality=self.preview_quality_var.get()
        if quality not in preview_tools.PREVIEW_QUALITIES:
            self.preview_quality_var.set('Auto')
            return
        self._close_cached_capture()
        self.show_frame()
        self.status_var.set(f'Preview processing quality: {quality}. Display pixels depend on monitor size.')

    def _source_for_project(self):
        candidates=[]
        if 0<=self.selected<len(self.project.clips):
            candidates.append(self.project.clips[self.selected])
        candidates.extend(self.project.clips)
        for c in candidates:
            if c.kind=='video' and os.path.isfile(c.path):return c.path
        for path in self.media_paths:
            if engine.kind_for(path)=='video' and os.path.isfile(path):return path
        return None

    def match_source(self):
        path=self._source_for_project()
        if not path:
            messagebox.showinfo('Match source','Import a video and add it to the timeline first.')
            return
        try:
            source=engine.probe(path)
            w,h,fps=preview_tools.source_project_format(source.width,source.height,source.fps)
            self._snapshot()
            self.project.width,self.project.height,self.project.fps=w,h,fps
            self._refresh_all()
            self.status_var.set(f'Project matched to {w}×{h} at {fps} FPS ({Path(path).name}).')
        except Exception as exc:messagebox.showerror('Match source',str(exc))

    def canvas_template_dialog(self):
        if self.exporting:return
        dialog=tk.Toplevel(self)
        dialog.title('Canvas templates / Auto Fill')
        dialog.configure(bg=CARD);dialog.geometry('430x480');dialog.transient(self);dialog.grab_set()
        self._label(dialog,'AUTO FILL CANVAS',14,ACCENT2,True).pack(anchor='w',padx=20,pady=(18,10))
        self._label(dialog,'Canvas resolution',10,MUTED).pack(anchor='w',padx=20)
        res=tk.StringVar(value=f'{self.project.width} × {self.project.height}' if self.project.canvas_mode=='blur' else '1080 × 1920')
        ttk.Combobox(dialog,state='readonly',values=preview_tools.PROJECT_RESOLUTIONS,textvariable=res,style='Field.TCombobox').pack(fill='x',padx=20,pady=(3,12))
        self._label(dialog,'Background template',10,MUTED).pack(anchor='w',padx=20)
        mode=tk.StringVar(value='Auto Fill / Blurred video')
        ttk.Combobox(dialog,state='readonly',values=('Auto Fill / Blurred video','Normal / Black'),textvariable=mode,style='Field.TCombobox').pack(fill='x',padx=20,pady=(3,8))
        _,clip,_=self.project.clip_at(self.playhead)
        blur=tk.DoubleVar(value=self.project.canvas_blur)
        brightness=tk.DoubleVar(value=self.project.canvas_brightness)
        zoom=tk.DoubleVar(value=100*(clip.foreground_scale if clip else 1.65))
        for title,var,lo,hi in [('Background blur',blur,0,100),('Background brightness (%)',brightness,0,150),('Foreground size (%) — current clip',zoom,25,400)]:
            self._label(dialog,title,10,MUTED).pack(anchor='w',padx=20,pady=(4,0))
            tk.Scale(dialog,from_=lo,to=hi,orient='horizontal',variable=var,resolution=1,bg=CARD,fg=TEXT,highlightthickness=0,troughcolor=CARD2).pack(fill='x',padx=20)
        def apply():
            w,h=preview_tools.parse_resolution(res.get())
            self._snapshot()
            self.project.width,self.project.height=w,h
            self.project.canvas_mode='blur' if mode.get().startswith('Auto Fill') else 'black'
            self.project.canvas_blur=blur.get()
            self.project.canvas_brightness=brightness.get()
            if clip is not None:clip.foreground_scale=zoom.get()/100
            self._canvas_edit=self.project.canvas_mode=='blur'
            self._monitor_selection='frame' if self._canvas_edit else 'text'
            self.canvas_frame_btn.configure(text='FRAME ON' if self._canvas_edit else 'FRAME')
            self._refresh_all()
            self.status_var.set('Canvas template applied. Drag foreground or its corners; scroll to zoom.')
            dialog.destroy()
        self._button(dialog,'APPLY TEMPLATE',apply,True).pack(fill='x',padx=20,pady=12)

    def _canvas_toggle_edit(self):
        self._canvas_edit=not self._canvas_edit and self.project.canvas_mode=='blur'
        self._monitor_selection='frame' if self._canvas_edit else 'text'
        self._canvas_drag=None
        self.canvas_frame_btn.configure(text='FRAME ON' if self._canvas_edit else 'FRAME')
        self._paint_caption_monitor()
        self.status_var.set('Frame editing: click text to move it; click video to frame it. Corners resize.' if self._canvas_edit else 'Text editing / normal preview.')

    def _canvas_handles(self,hit):
        clip,left,top,w,h,fw,fh,x,y=hit
        x1=max(3,x);x2=min(w-4,x+fw);y1=max(3,y);y2=min(h-4,y+fh)
        return [(left+xx,top+yy) for xx,yy in ((x1,y1),(x2,y1),(x1,y2),(x2,y2))]

    def _canvas_target(self,event):
        hit=getattr(self,'_canvas_hit',None)
        if not self._canvas_edit or not hit or self.project.canvas_mode!='blur':return None
        clip,left,top,w,h,fw,fh,x,y=hit
        _,current,_=self.project.clip_at(self.playhead)
        if current is not clip:return None
        if not (left<=event.x<=left+w and top<=event.y<=top+h):return None
        for i,(hx,hy) in enumerate(self._canvas_handles(hit)):
            if abs(event.x-hx)<=9 and abs(event.y-hy)<=9:return i
        if x<=event.x-left<=x+fw and y<=event.y-top<=y+fh:return 'move'
        return None

    def _monitor_press(self,event):
        if self.exporting:return
        if hasattr(self,'preview_label'):self.preview_label.focus_set()
        self._canvas_drag=self._caption_drag=self._caption_resize=None
        if not self._canvas_edit or self.project.canvas_mode!='blur':return self._caption_press(event)
        selected=getattr(self,'_monitor_selection','frame')
        if getattr(self,'_caption_hit',None) is not None:
            # The text is above the video: clicking it always wins hit testing.
            if self._caption_under_mouse(event) or (selected=='text' and self._caption_handle(event) is not None):
                self._monitor_selection='text'
                return self._caption_press(event,allow_resize=selected=='text')
        target=self._canvas_target(event)
        if target is None:return
        self._monitor_selection='frame'
        self._stop_preview_audio()
        self._invalidate_monitor_fx()
        clip,left,top,w,h,fw,fh,x,y=self._canvas_hit
        # Project-normalized position and proportional scaling from the visible handle.
        vx=event.x-(left+x+fw/2);vy=event.y-(top+y+fh/2)
        self._canvas_drag=(clip,target,event.x,event.y,w,h,vx,vy,clip.foreground_scale,clip.foreground_x,clip.foreground_y,False)
        self._paint_caption_monitor()
        return 'break'

    def _monitor_move(self,event):
        # Keep the target chosen on mouse-down even when the cursor crosses layers.
        if getattr(self,'_caption_drag',None) is not None or getattr(self,'_caption_resize',None) is not None:
            return self._caption_move(event)
        if not self._canvas_edit or self.project.canvas_mode!='blur':return self._caption_move(event)
        if not self._canvas_drag:return
        clip,target,sx,sy,w,h,vx,vy,scale,cx,cy,snapped=self._canvas_drag
        _,current,_=self.project.clip_at(self.playhead)
        if clip is not current:self._canvas_drag=None;return
        dx,dy=event.x-sx,event.y-sy
        if not snapped:
            if abs(dx)+abs(dy)<2:return
            self._snapshot()
            self._canvas_drag=self._canvas_drag[:-1]+(True,)
        if target=='move':
            clip.foreground_x=engine.canvas_value(cx+dx/w,0,1,.5)
            clip.foreground_y=engine.canvas_value(cy+dy/h,0,1,.5)
        else:
            factor=1+(dx*vx+dy*vy)/max(1,vx*vx+vy*vy)
            clip.foreground_scale=engine.canvas_value(scale*factor,.25,4,1.65)
        self._paint_caption_monitor()
        return 'break'

    def _monitor_release(self,event):
        if getattr(self,'_caption_drag',None) is not None or getattr(self,'_caption_resize',None) is not None:
            return self._caption_release(event)
        if not self._canvas_edit or self.project.canvas_mode!='blur':return self._caption_release(event)
        if self._canvas_drag:
            self._canvas_drag=None
            self.status_var.set('Foreground framing saved in project. Ctrl+Z to undo.')
        return 'break'

    def _monitor_hover(self,event):
        if not self._canvas_edit or self.project.canvas_mode!='blur':return self._caption_hover(event)
        if getattr(self,'_caption_hit',None) is not None and (self._caption_under_mouse(event) or (getattr(self,'_monitor_selection','frame')=='text' and self._caption_handle(event) is not None)):
            if getattr(self,'_monitor_selection','frame')=='text':return self._caption_hover(event)
            self.preview_label.configure(cursor='fleur')
            return
        target=self._canvas_target(event)
        cursor='fleur' if target=='move' else ('size_nw_se' if os.name=='nt' else 'sizing') if target is not None else ''
        try:self.preview_label.configure(cursor=cursor)
        except tk.TclError:self.preview_label.configure(cursor='fleur' if cursor else '')

    def _monitor_reset(self,event):
        if not self._canvas_edit or self.project.canvas_mode!='blur':return self._caption_reset(event)
        if getattr(self,'_caption_hit',None) is not None and self._caption_under_mouse(event):
            self._monitor_selection='text'
            return self._caption_reset(event)
        if self.exporting or not self._canvas_hit:return
        clip=self._canvas_hit[0]
        self._snapshot()
        clip.foreground_scale,clip.foreground_x,clip.foreground_y=1.65,.5,.5
        self._paint_caption_monitor()
        return 'break'

    def _canvas_wheel(self,event):
        if not self._canvas_edit or self.project.canvas_mode!='blur' or self.exporting or not self._canvas_hit:return
        clip=self._canvas_hit[0]
        _,current,_=self.project.clip_at(self.playhead)
        if current is not clip:return
        self._snapshot()
        clip.foreground_scale=engine.canvas_value(clip.foreground_scale*(1.1 if event.delta>0 else 1/1.1),.25,4,1.65)
        self._paint_caption_monitor()
        return 'break'

    def project_settings_dialog(self):
        dialog=tk.Toplevel(self)
        dialog.title('Project Format (independent of preview and export)')
        dialog.configure(bg=CARD)
        dialog.geometry('460x345')
        dialog.resizable(False,False)
        dialog.transient(self);dialog.grab_set()
        self._label(dialog,'PROJECT RESOLUTION & FRAME RATE',13,ACCENT2,True).pack(anchor='w',padx=20,pady=(18,14))
        self._label(dialog,'Project resolution',9,MUTED).pack(anchor='w',padx=20)
        res_var=tk.StringVar(value=f'{self.project.width} × {self.project.height}')
        resolution=ttk.Combobox(dialog,state='readonly',values=preview_tools.PROJECT_RESOLUTIONS,
                                 textvariable=res_var,style='Field.TCombobox')
        resolution.pack(fill='x',padx=20,pady=(3,13))
        self._label(dialog,'Project frame rate',9,MUTED).pack(anchor='w',padx=20)
        fps_var=tk.StringVar(value=str(self.project.fps))
        ttk.Combobox(dialog,state='readonly',values=['24','30','60','120','240'],
                     textvariable=fps_var,style='Field.TCombobox').pack(fill='x',padx=20,pady=(3,13))
        self._label(dialog,'Preview FPS and preview quality are changed above the monitor.',9,MUTED).pack(anchor='w',padx=20,pady=(0,13))
        def apply():
            try:
                w,h=preview_tools.parse_resolution(res_var.get())
                fps=int(fps_var.get())
                if fps not in (24,30,60,120,240):raise ValueError('Unsupported project FPS')
                self._snapshot()
                self.project.width,self.project.height,self.project.fps=w,h,fps
                self._refresh_all()
                dialog.destroy()
            except Exception as exc:messagebox.showerror('Project format',str(exc),parent=dialog)
        self._button(dialog,'APPLY PROJECT FORMAT',apply,True).pack(fill='x',padx=20)

    def open_autodirector(self):
        if self.active_section == 'autodirector':return
        self._stop_preview_audio()
        self.play_btn.configure(text='▶  Play')
        self.editor_workspace.pack_forget()
        self.autodirector_workspace.pack(side='top',fill='both',expand=True,before=self.footer)
        self.active_section='autodirector'
        self.autodirector_view.refresh()
        self.status_var.set('AutoDirector: select only the videos you want. Cutting and rendering are future stages.')

    def show_editor(self):
        if self.active_section == 'editor':return
        self.autodirector_view.save()
        self.autodirector_workspace.pack_forget()
        self.editor_workspace.pack(side='top',fill='both',expand=True,before=self.footer)
        self.active_section='editor'
        self.status_var.set('Editor ready. Your selected AutoDirector videos stay saved between sessions.')

    def open_update_center(self):
        update_center.open_update_center(self)

    def _quality_editor_project(self):
        if not self.project.clips:raise ValueError('Add a clip to the Editor timeline first.')
        return copy.deepcopy(self.project)

    def open_quality_lab(self, selected_preset=None, source_path=None):
        editor_context=self.active_section=='editor' and source_path is None
        fx_provider=(lambda: getattr(self.project,'_cazy_visual_fx',[])) if editor_context else None
        timeline_provider=self._quality_editor_project if editor_context and self.project.clips else None
        timeline_renderer=_render_editor_pipeline if timeline_provider is not None else None
        # Opening Quality Lab from AutoDirector must show its selected recipe,
        # rather than the last-used or hardcoded default settings.
        if selected_preset is None and self.active_section == 'autodirector':
            selected_preset = self.autodirector_view.preset_var.get()
            if source_path is None:
                i = self.autodirector_view._selected()
                if i >= 0:
                    source_path = self.autodirector_view.state['queue'][i]['path']
        if self.quality_lab_window is not None:
            try:
                if self.quality_lab_window.winfo_exists():
                    self.quality_lab_window.set_editor_fx_provider(fx_provider)
                    self.quality_lab_window.set_editor_timeline(timeline_provider,timeline_renderer)
                    if not editor_context:
                        self.quality_lab_window.timeline_clip=None
                        self.quality_lab_window.use_timeline_trim.set(False)
                    if editor_context and 0<=self.selected<len(self.project.clips) and self.project.clips[self.selected].kind=='video':
                        clip=self.project.clips[self.selected]
                        self.quality_lab_window.timeline_clip=copy.deepcopy(clip)
                        self.quality_lab_window.use_timeline_trim.set(True)
                        self.quality_lab_window.load_path(clip.path)
                    if source_path and Path(source_path).is_file():
                        self.quality_lab_window.load_path(source_path)
                    if selected_preset and selected_preset != 'Use last-used settings':
                        self.quality_lab_window.apply_named_preset(selected_preset)
                    self.quality_lab_window.lift()
                    return
            except tk.TclError:pass
        preferred=source_path if source_path and Path(source_path).is_file() else None
        timeline_clip=None
        if preferred is None and 0<=self.selected<len(self.project.clips):
            clip=self.project.clips[self.selected]
            if clip.kind=='video':
                preferred=clip.path
                timeline_clip=copy.deepcopy(clip)
        if preferred is None and timeline_provider is not None:
            _,clip,_=self.project.clip_at(self.playhead)
            clip=clip or self.project.clips[0]
            if clip.kind=='video':
                preferred=clip.path
                timeline_clip=copy.deepcopy(clip)
        if preferred is None:
            for p in self.media_paths:
                if engine.kind_for(p)=='video' and os.path.isfile(p):
                    preferred=p;break
        self.quality_lab_window=quality_ui.QualityLab(
            self,preferred,timeline_clip=timeline_clip,selected_preset=selected_preset,editor_fx_provider=fx_provider,
            editor_timeline_provider=timeline_provider,editor_timeline_renderer=timeline_renderer)

    def _close_cached_capture(self):
        # A worker thread owns the video capture. Never release it on the UI thread.
        self.preview_generation = self.preview_decoder.invalidate(reset=True)
        self.cached_pic = None

    def _preview_resized(self, event=None):
        # Configure events can fire repeatedly while resizing the window.
        if self._pending_resize is not None:
            self.after_cancel(self._pending_resize)
        self._pending_resize=self.after(90,self._redraw_preview_after_resize)

    def _redraw_preview_after_resize(self):
        self._pending_resize=None
        self.show_frame()

    def _invalidate_monitor_fx(self):
        self._fx_preview_epoch+=1
        self._fx_preview_serial=-1
        self._fx_preview_worker.clear()

    def _toggle_monitor_fx(self):
        self._fx_preview_enabled.set(not self._fx_preview_enabled.get())
        self.fx_monitor_button.configure(text='FX: ON' if self._fx_preview_enabled.get() else 'FX: OFF')
        self._invalidate_monitor_fx();self.show_frame()

    def _monitor_fx_stack(self):
        if not self._fx_preview_enabled.get():return []
        return [item for item in getattr(self.project,'_cazy_visual_fx',[])
                if item.get('enabled',True) and float(item.get('amount',50))>0]

    def show_frame(self):
        if not hasattr(self,'preview_label'):
            return
        idx,clip,local=self.project.clip_at(self.playhead)
        stack=self._monitor_fx_stack()
        key=(id(self.project),idx,json.dumps(stack,sort_keys=True))
        if key!=self._fx_preview_key:
            self._fx_preview_key=key;self._invalidate_monitor_fx()
        if self._caption_monitor is not None and self._caption_monitor[0] is not clip:
            self._caption_monitor=self._caption_hit=self._caption_drag=self._caption_resize=None
            self._canvas_hit=self._canvas_drag=None
        if clip is None:
            self.preview_generation=self.preview_decoder.invalidate()
            self.preview_label.configure(image='',text='Import your first clip  ↗\n\nThen add it to the timeline.')
            self.cached_pic=None
            return
        source_time=clip.start+local*clip.speed
        self.preview_caption=(clip,clip.caption.strip())
        self.preview_generation=self.preview_decoder.request(
            clip.path, clip.kind, source_time,
            max(160,self.preview_area.winfo_width()-4),
            max(100,self.preview_area.winfo_height()-4),
            self.preview_quality_var.get())

    def _display_monitor_frame(self,frame,caption):
        clip,text=caption
        _,current,_=self.project.clip_at(self.playhead)
        if current is not clip:
            return
        # Retain the unpainted decoded frame for immediate drag feedback.
        self._caption_monitor=(clip,frame)
        self._paint_caption_monitor()
        self.preview_count+=1

    def _paint_caption_monitor(self):
        if self._caption_monitor is None:return
        clip,raw=self._caption_monitor
        _,current,_=self.project.clip_at(self.playhead)
        if current is not clip:return
        width=max(1,self.preview_label.winfo_width())
        height=max(1,self.preview_label.winfo_height())
        if width<=1 or height<=1:return
        frame=raw.copy()
        self._caption_hit=None
        text=clip.caption.strip()
        self._canvas_hit=None
        auto_fill=getattr(self.project,'canvas_mode','black')=='blur'
        if text or auto_fill:
            pw,ph=int(self.project.width),int(self.project.height)
            scale=min(width/pw,height/ph)
            fw,fh=max(1,round(pw*scale)),max(1,round(ph*scale))
            if auto_fill:
                frame,(cw,ch,cx,cy)=engine.canvas_preview(raw,fw,fh,clip,self.project)
                left,top=(width-fw)//2,(height-fh)//2
                self._canvas_hit=(clip,left,top,fw,fh,cw,ch,cx,cy)
                if getattr(self,'_canvas_edit',False) and not getattr(self,'playing',False) and (getattr(self,'_monitor_selection','frame')!='text' or not text):
                    draw=ImageDraw.Draw(frame)
                    points=self._canvas_handles(self._canvas_hit)
                    x1,y1=points[0];x2,y2=points[3]
                    draw.rectangle((x1-left,y1-top,x2-left,y2-top),outline=ACCENT2,width=1)
                    for hx,hy in points:draw.rectangle((hx-left-3,hy-top-3,hx-left+3,hy-top+3),fill='white',outline=ACCENT2)
            else:
                frame.thumbnail((fw,fh),Image.Resampling.BILINEAR)
                canvas=Image.new('RGB',(fw,fh),'black')
                canvas.paste(frame,((fw-frame.width)//2,(fh-frame.height)//2))
                frame=canvas
            size=engine.caption_scale_value(clip.caption_scale)
            key=(text,pw,ph,fw,fh,size)
            if self._caption_cache is None or self._caption_cache[0]!=key:
                bitmap=engine.caption_bitmap(text,pw,ph,scale=size) if text else None
                if bitmap is not None:
                    bw,bh=bitmap.size
                    scaled=bitmap.resize((max(1,round(bw*fw/pw)),max(1,round(bh*fh/ph))),Image.Resampling.LANCZOS)
                    self._caption_cache=(key,bw,bh,scaled)
                else:self._caption_cache=None
            if self._caption_cache is not None:
                _,bw,bh,bitmap=self._caption_cache
                px,py=engine.caption_placement(pw,ph,bw,bh,clip.caption_x,clip.caption_y)
                x,y=round(px*fw/pw),round(py*fh/ph)
                frame.paste(bitmap,(x,y),bitmap)
                left,top=(width-fw)//2,(height-fh)//2
                self._caption_hit=(clip,left,top,fw,fh,x,y,bitmap.width,bitmap.height)
                if not getattr(self,'playing',False) and (not (auto_fill and getattr(self,'_canvas_edit',False)) or getattr(self,'_monitor_selection','frame')=='text'):
                    draw=ImageDraw.Draw(frame)
                    draw.rectangle((max(0,x-2),max(0,y-2),
                        min(fw-1,x+bitmap.width+1),min(fh-1,y+bitmap.height+1)),outline=ACCENT2,width=1)
                    for hx,hy in self._caption_corners(self._caption_hit):
                        hx-=left;hy-=top
                        draw.rectangle((max(0,hx-3),max(0,hy-3),min(fw-1,hx+3),min(fh-1,hy+3)),
                                       fill='white',outline=ACCENT2)
        else:frame.thumbnail((width,height),Image.Resampling.BILINEAR)
        self.cached_pic=ImageTk.PhotoImage(frame)
        self.preview_label.configure(image=self.cached_pic,text='')

    def _caption_under_mouse(self,event):
        hit=self._caption_hit
        if hit is None:return False
        clip,left,top,fw,fh,x,y,bw,bh=hit
        _,current,_=self.project.clip_at(self.playhead)
        return current is clip and left+x-6<=event.x<=left+x+bw+6 and top+y-6<=event.y<=top+y+bh+6

    def _caption_corners(self,hit):
        _,left,top,fw,fh,x,y,bw,bh=hit
        x1=left+max(0,x-2);x2=left+min(fw-1,x+bw+1)
        y1=top+max(0,y-2);y2=top+min(fh-1,y+bh+1)
        return ((x1,y1),(x2,y1),(x1,y2),(x2,y2))

    def _caption_handle(self,event):
        hit=self._caption_hit
        if hit is None:return None
        _,current,_=self.project.clip_at(self.playhead)
        if current is not hit[0]:return None
        corners=self._caption_corners(hit)
        index=min(range(4),key=lambda i:(event.x-corners[i][0])**2+(event.y-corners[i][1])**2)
        hx,hy=corners[index]
        return index if abs(event.x-hx)<=5 and abs(event.y-hy)<=5 else None

    def _caption_hover(self,event):
        handle=self._caption_handle(event)
        resize=getattr(self,'_caption_resize',None)
        cursor=('size_nw_se' if os.name=='nt' else 'sizing') if resize or handle is not None else ('fleur' if self._caption_drag or self._caption_under_mouse(event) else '')
        try:self.preview_label.configure(cursor=cursor)
        except tk.TclError:self.preview_label.configure(cursor='fleur' if cursor else '')

    def _caption_sync_size(self,clip):
        index=getattr(self,'selected',-1)
        if 0<=index<len(self.project.clips) and self.project.clips[index] is clip and hasattr(self,'caption_size_var'):
            self.caption_size_var.set(f'{clip.caption_scale*100:.1f}')

    def _caption_press(self,event,allow_resize=True):
        handle=self._caption_handle(event) if allow_resize else None
        if self.exporting or (handle is None and not self._caption_under_mouse(event)):return
        self._stop_preview_audio()
        self._invalidate_monitor_fx()
        clip,left,top,fw,fh,x,y,bw,bh=self._caption_hit
        if handle is not None:
            hx,hy=self._caption_corners(self._caption_hit)[handle]
            vx=hx-(left+x+bw/2);vy=hy-(top+y+bh/2)
            self._caption_resize=(clip,event.x,event.y,vx,vy,engine.caption_scale_value(clip.caption_scale),False)
            self._caption_drag=None
            self._paint_caption_monitor()
            return 'break'
        self._caption_drag=(clip,event.x-(left+x+bw/2),event.y-(top+y+bh/2),False)
        self._paint_caption_monitor()
        return 'break'

    def _caption_move(self,event):
        resize=getattr(self,'_caption_resize',None)
        if resize is not None:
            clip,sx,sy,vx,vy,initial,snapped=resize
            _,current,_=self.project.clip_at(self.playhead)
            if current is not clip:
                self._caption_resize=None;return
            factor=1+((event.x-sx)*vx+(event.y-sy)*vy)/max(1.,vx*vx+vy*vy)
            value=engine.caption_scale_value(initial*factor)
            if not snapped:
                if abs(value-initial)<.01:return
                self._snapshot()
                self._caption_resize=(clip,sx,sy,vx,vy,initial,True)
            clip.caption_scale=value
            self._caption_sync_size(clip)
            self._paint_caption_monitor()
            return 'break'
        if self._caption_drag is None or self._caption_hit is None:return
        clip,dx,dy,snapped=self._caption_drag
        shown,left,top,fw,fh,x,y,bw,bh=self._caption_hit
        _,current,_=self.project.clip_at(self.playhead)
        if current is not clip or shown is not clip:
            self._caption_drag=None;return
        nx=max(bw/(2*fw),min(1-bw/(2*fw),(event.x-left-dx)/fw))
        ny=max(bh/(2*fh),min(1-bh/(2*fh),(event.y-top-dy)/fh))
        if not snapped:
            if abs(nx-(x+bw/2)/fw)<1/fw and abs(ny-(y+bh/2)/fh)<1/fh:return
            self._snapshot()
            self._caption_drag=(clip,dx,dy,True)
        clip.caption_x,clip.caption_y=nx,ny
        self._paint_caption_monitor()
        return 'break'

    def _caption_release(self,event):
        resize=getattr(self,'_caption_resize',None)
        if resize is not None:
            self._caption_resize=None
            self._paint_caption_monitor()
            if resize[-1]:self.status_var.set(f'Caption size: {resize[0].caption_scale*100:.0f}% — Ctrl+Z to undo.')
            self._caption_hover(event)
            return 'break'
        if self._caption_drag is None:return
        moved=self._caption_drag[3]
        self._caption_drag=None
        self._paint_caption_monitor()
        if moved:self.status_var.set('Caption moved. Ctrl+Z to undo; right-click text to reset.')
        self._caption_hover(event)
        return 'break'

    def _caption_reset(self,event):
        if self.exporting or not self._caption_under_mouse(event):return
        clip=self._caption_hit[0]
        if (clip.caption_x,clip.caption_y)!=(.5,.8):
            self._snapshot()
            clip.caption_x,clip.caption_y=.5,.8
            self._paint_caption_monitor()
            self.status_var.set('Caption position reset.')
        return 'break'

    def _poll_preview(self):
        try:
            newest=None
            try:
                while True:newest=self.preview_decoder.results.get_nowait()
            except queue.Empty:pass
            if newest is not None:
                sequence,frame,error=newest
                if sequence==self.preview_generation:
                    if error:
                        self.preview_label.configure(image='',text='Cannot preview this frame\n'+error[:130])
                        self.cached_pic=None
                        self._caption_monitor=self._caption_hit=self._caption_drag=self._caption_resize=None
                    elif frame is not None:
                        stack=self._monitor_fx_stack()
                        if stack:
                            if not self.playing:self.fx_monitor_button.configure(text='FX: …')
                            self._fx_preview_worker.submit((self._fx_preview_epoch,sequence,frame,self.preview_caption,copy.deepcopy(stack)))
                        else:
                            self._display_monitor_frame(frame,self.preview_caption)
            result=self._fx_preview_worker.take()
            if result is not None:
                epoch,sequence,frame,caption,error=result
                # During playback show the newest completed frame, even when decode is ahead.
                # Paused scrubbing requires an exact match to the latest requested frame.
                if (epoch==self._fx_preview_epoch and sequence>self._fx_preview_serial
                        and (self.playing or sequence==self.preview_generation) and self._monitor_fx_stack()):
                    self._fx_preview_serial=sequence
                    self._display_monitor_frame(frame,caption)
                    if error:
                        self.fx_monitor_button.configure(text='FX: ERROR')
                        self.status_var.set('Monitor FX preview failed: '+error[:180])
                    else:self.fx_monitor_button.configure(text='FX: ON')
        except tk.TclError:return
        self.after(25,self._poll_preview)

    def _update_clock(self):
        if hasattr(self,'clock_label'):
            self.clock_label.configure(text=f'{engine.fmt_time(self.playhead)} / {engine.fmt_time(self.project.duration)}')

    def _stop_preview_audio(self):
        self._audio_pending=False
        self.playing=False
        self._audio_device.close()
        self.play_btn.configure(text='▶  Play')

    def _invalidate_preview_audio(self):
        self._stop_preview_audio()
        if self._audio_cancel is not None:
            self._audio_cancel.set()
        self._audio_cancel=None
        if self._audio_folder:
            shutil.rmtree(self._audio_folder,ignore_errors=True)
        self._audio_folder=None
        self._audio_file=None

    def toggle_preview_audio(self):
        enabled=not self._audio_enabled.get()
        resume=self.playing or self._audio_pending
        self._stop_preview_audio()
        self._audio_enabled.set(enabled)
        self.status_var.set('Preview audio enabled.' if enabled else 'Preview audio muted (export unchanged).')
        if resume:self.toggle_play()

    def _begin_preview_clock(self):
        self.playing=True
        self._audio_pending=False
        self.play_last=time.monotonic()
        self.play_btn.configure(text='❚❚  Pause')

    def _play_prepared_audio(self):
        try:
            self._audio_device.play(self._audio_file,self.playhead)
            self.status_var.set('Playing preview with gameplay + background audio.')
        except Exception as exc:
            self._audio_device.close()
            self.status_var.set('Preview audio unavailable: '+str(exc)[:180])
        self._begin_preview_clock()

    def _prepare_preview_audio(self):
        self._audio_pending=True
        self.play_btn.configure(text='Cancel audio')
        self.status_var.set('Preparing preview audio (gameplay + music)…')
        # One immutable project snapshot per mix. Tk stays on the main thread.
        if self._audio_cancel is not None:
            return
        cancel=threading.Event()
        self._audio_cancel=cancel
        project=copy.deepcopy(self.project)
        results=self._audio_results
        def run():
            folder=None
            try:
                folder=tempfile.mkdtemp(prefix='cazy_preview_audio_')
                path=_build_preview_audio(project,folder,cancel)
                if cancel.is_set():
                    shutil.rmtree(folder,ignore_errors=True)
                    return
                results.put((cancel,folder,path,None))
            except Exception as exc:
                if folder:shutil.rmtree(folder,ignore_errors=True)
                if not cancel.is_set():results.put((cancel,None,None,str(exc)))
        threading.Thread(target=run,daemon=True).start()

    def _poll_preview_audio(self):
        try:
            while True:
                token,folder,path,error=self._audio_results.get_nowait()
                if token is not self._audio_cancel or token.is_set():
                    if folder:shutil.rmtree(folder,ignore_errors=True)
                    continue
                self._audio_cancel=None
                if error:
                    if self._audio_pending:
                        self.status_var.set('Preview audio unavailable: '+error[:180])
                        self._begin_preview_clock()
                    continue
                self._audio_folder=folder
                self._audio_file=path
                if self._audio_pending and self._audio_enabled.get():
                    self._play_prepared_audio()
        except queue.Empty:
            pass
        self.after(75,self._poll_preview_audio)

    def seek(self,t):
        self._invalidate_monitor_fx()
        was_playing=self.playing
        self.playhead=max(0,min(t,self.project.duration))
        if was_playing:
            self.play_last=time.monotonic()
            if self._audio_device.is_open:
                if self.playhead>=self.project.duration:
                    self._stop_preview_audio()
                else:
                    self._play_prepared_audio()
        self.show_frame();self._update_timeline_playhead();self._update_clock()

    def toggle_play(self):
        if not self.project.clips or self.exporting:return
        if self.playing or self._audio_pending:
            self._stop_preview_audio()
            self._invalidate_monitor_fx();self.show_frame()
            return
        if self.playhead>=self.project.duration:self.playhead=0
        if not self._audio_enabled.get() or os.name!='nt':
            self._begin_preview_clock()
        elif self._audio_file:
            self._play_prepared_audio()
        else:
            self._prepare_preview_audio()

    def _tick(self):
        try:
            if self.playing:
                now=time.monotonic()
                audio_position=self._audio_device.position()
                if audio_position is None:
                    self.playhead+=now-self.play_last
                else:
                    self.playhead=audio_position
                self.play_last=now
                if self.playhead>=self.project.duration-.025:
                    self.playhead=self.project.duration
                    self._stop_preview_audio()
                    self._invalidate_monitor_fx();self.show_frame()
                if now-self.frame_last >= 1.0/max(1,self.preview_target):
                    self.frame_last=now
                    self.show_frame();self._update_timeline_playhead();self._update_clock()
                if now-self.preview_stats_from >= 1.0:
                    self.preview_actual=self.preview_count/max(.001,now-self.preview_stats_from)
                    self.preview_count=0;self.preview_stats_from=now
                    self.preview_fps_stats.configure(text=f'target {self.preview_target} | actual {self.preview_actual:.0f}')
            # Tk tick cadence targets the selected rate; actual measured FPS is
            # displayed honestly and may be lower due to decoding/screen refresh.
            self.after(max(8, int(1000/max(1,self.preview_target))),self._tick)
        except tk.TclError:
            pass

    def save_project(self,as_new=False):
        path=self.project_file
        if as_new or not path:
            path=filedialog.asksaveasfilename(title='Save Cazy Studio project',defaultextension='.cazy.json',
                         filetypes=[('Cazy Studio Project','*.cazy.json'),('JSON Files','*.json')])
        if not path:return
        try:
            data=json.loads(self.project.to_json())
            data['cazy_music_segments']=self._music_segments()
            data['cazy_track_settings']=self._track_settings()
            data['cazy_visual_fx']=getattr(self.project,'_cazy_visual_fx',[])
            data['cazy_detached_audio']=self._detached_audio()
            data['cazy_audio_links']=[getattr(c,'_cazy_audio_detached',False) for c in self.project.clips]
            Path(path).write_text(json.dumps(data,indent=2),encoding='utf-8')
            self.project_file=path
            self.status_var.set('Project saved: '+Path(path).name)
        except OSError as exc:messagebox.showerror('Save project',str(exc))

    def open_demo(self):
        demo=Path(__file__).resolve().parent/'Demo'/'Demo_Project.cazy.json'
        if demo.is_file():
            self._load_project(str(demo))
        else:
            messagebox.showerror('Demo missing','Demo assets were not included in this installation.')

    def open_project(self):
        path=filedialog.askopenfilename(title='Open Cazy Studio project',filetypes=[('Cazy Studio Project','*.cazy.json *.json')])
        if path:self._load_project(path)

    def _load_project(self,path):
        try:
            data=json.loads(Path(path).read_text(encoding='utf-8'))
            segments=data.pop('cazy_music_segments',None)
            tracks=data.pop('cazy_track_settings',None)
            visual_fx=data.pop('cazy_visual_fx',[])
            detached=data.pop('cazy_detached_audio',[])
            links=data.pop('cazy_audio_links',[])
            project=engine.Project.from_json(json.dumps(data))
            if tracks is not None:project._cazy_track_settings=tracks
            for effect in visual_fx:
                if effect.get('lut') and not os.path.isabs(effect['lut']):effect['lut']=str((Path(path).resolve().parent/effect['lut']).resolve())
            project._cazy_visual_fx=visual_fx
            for item in detached:
                if not os.path.isabs(item['path']):item['path']=str((Path(path).resolve().parent/item['path']).resolve())
            project._cazy_detached_audio=detached
            for clip,link in zip(project.clips,links):clip._cazy_audio_detached=link
            self._audio_selected=-1
            if segments is not None:
                for item in segments:
                    if not os.path.isabs(item['path']):item['path']=str((Path(path).resolve().parent/item['path']).resolve())
                project._cazy_music_segments=segments
            self._music_selected=-1
            # Relative asset paths make the bundled demo portable after extraction.
            base=Path(path).resolve().parent
            for clip in project.clips:
                if not os.path.isabs(clip.path): clip.path=str((base/clip.path).resolve())
            if project.music_path and not os.path.isabs(project.music_path):
                project.music_path=str((base/project.music_path).resolve())
            self.project=project
            self.project_file=path
            self.selected=0 if project.clips else -1
            self.playhead=0
            self.media_paths=[];self.media_list.delete(0,'end')
            for c in project.clips:
                if c.path not in self.media_paths:
                    self.media_paths.append(c.path)
                    self.media_list.insert('end',f'▣  {Path(c.path).name[:32]}')
            if project.music_path and project.music_path not in self.media_paths:
                self.media_paths.append(project.music_path)
                self.media_list.insert('end',f'♫  {Path(project.music_path).name[:32]}')
            self.undo_stack.clear();self.redo_stack.clear()
            self._close_cached_capture()
            self._refresh_all()
            missing=[p for p in self.media_paths if not os.path.isfile(p)]
            if missing:
                messagebox.showwarning('Missing media','Some files moved since the project was saved:\n'+'\n'.join(missing[:5]))
            self.status_var.set('Opened '+Path(path).name)
        except Exception as exc:messagebox.showerror('Open project',str(exc))

    def export_dialog(self):
        if not self.project.clips:
            messagebox.showinfo('Export MP4','Add video or image clips to the timeline first.')
            return
        if self.exporting:return
        dialog=tk.Toplevel(self)
        dialog.title(f'Cazy Studio v{APP_VERSION} — GPU / AI Export')
        dialog.configure(bg=CARD)
        dialog.geometry('540x710')
        dialog.resizable(False,False)
        dialog.transient(self)
        dialog.grab_set()
        self._label(dialog,'EXPORT YOUR EDIT',15,ACCENT2,True).pack(anchor='w',padx=20,pady=(20,14))
        self._label(dialog,'Resolution',10,MUTED).pack(anchor='w',padx=20)
        export_res=tk.StringVar(value=f'{self.project.width} × {self.project.height}')
        export_fps=tk.StringVar(value=str(self.project.fps))
        export_quality=tk.StringVar(value=self.project.render_quality)
        resolution=ttk.Combobox(dialog,state='readonly',values=['1280 × 720','1920 × 1080','2560 × 1440','3840 × 2160','1080 × 1920','1440 × 2560','2160 × 3840'],textvariable=export_res,style='Field.TCombobox')
        resolution.pack(fill='x',padx=20,pady=(3,11))
        self._label(dialog,'Frame rate',10,MUTED).pack(anchor='w',padx=20)
        ttk.Combobox(dialog,state='readonly',values=['24','30','60','120','240'],textvariable=export_fps,style='Field.TCombobox').pack(fill='x',padx=20,pady=(3,11))
        self._label(dialog,'Quality',10,MUTED).pack(anchor='w',padx=20)
        ttk.Combobox(dialog,state='readonly',values=tuple(engine.TEMPLATE_QUALITIES),textvariable=export_quality,style='Field.TCombobox').pack(fill='x',padx=20,pady=(3,14))
        self._label(dialog,'Editor processing pipeline',10,ACCENT2,True).pack(anchor='w',padx=20)
        pipeline=tk.StringVar(value=self.project.render_pipeline)
        ttk.Combobox(dialog,state='readonly',values=_EDITOR_RENDER_MODES,
            textvariable=pipeline,style='Field.TCombobox').pack(fill='x',padx=20,pady=(3,8))
        self._label(dialog,'AI sampling (only applies to neural upscaling)',9,MUTED).pack(anchor='w',padx=20)
        ai_sampling=tk.StringVar(value=self.project.render_sampling)
        ttk.Combobox(dialog,state='readonly',values=('Fast (30 FPS)','Balanced (60 FPS)','Every output frame'),
            textvariable=ai_sampling,style='Field.TCombobox').pack(fill='x',padx=20,pady=(3,8))
        tk.Label(dialog,text='NVIDIA Fast / Standard: lossless composition, final HQ H.264 encode. TikTok profiles use 1080 × 1920 at 60 FPS. Neural modes use their existing pipeline and require AI addons.',
            bg=CARD,fg=MUTED,wraplength=470,justify='left',anchor='w').pack(fill='x',padx=20,pady=(1,8))
        def setup_ai():
            installer=Path(__file__).resolve().parent/'Install_AI_Addons.bat'
            if os.name=='nt' and installer.is_file():
                if messagebox.askyesno('AI Addons','Install or repair official RIFE and Real-ESRGAN addons?',parent=dialog):
                    os.startfile(str(installer))
            else:
                messagebox.showinfo('AI Addons','Use Quality Lab > AI Addons Setup / Repair.',parent=dialog)
        self._button(dialog,'AI ADDONS SETUP',setup_ai,small=True).pack(anchor='w',padx=20,pady=(0,7))
        self._label(dialog,f'Estimated output duration: {engine.fmt_time(self.project.duration)}',9,MUTED).pack(anchor='w',padx=20,pady=(0,11))
        estimate=tk.StringVar()
        def refresh_estimate(*args):
            rate=engine.TIKTOK_BITRATES.get(export_quality.get())
            estimate.set(f'Estimated size: {(rate+.192)*self.project.duration/8:.1f} MB (target bitrate, approximate)' if rate else 'Estimated size: varies with source complexity (constant quality)')
        def choose_quality(*args):
            if export_quality.get() in engine.TIKTOK_BITRATES:
                export_res.set('1080 × 1920');export_fps.set('60')
                if pipeline.get() not in ('NVIDIA Fast','Standard editor'):pipeline.set('NVIDIA Fast')
            refresh_estimate()
        export_quality.trace_add('write',choose_quality)
        choose_quality()
        tk.Label(dialog,textvariable=estimate,bg=CARD,fg=MUTED,wraplength=490).pack(anchor='w',padx=20,pady=(0,5))
        def store_render_settings():
            if export_quality.get() in engine.TIKTOK_BITRATES:
                if (export_res.get(),export_fps.get())!=('1080 × 1920','60') or pipeline.get() not in ('NVIDIA Fast','Standard editor'):
                    messagebox.showerror('TikTok profile','Select 1080 × 1920, 60 FPS and NVIDIA Fast or Standard editor.',parent=dialog)
                    return False
            self._snapshot()
            self.project.width,self.project.height=preview_tools.parse_resolution(export_res.get())
            self.project.fps=int(export_fps.get())
            self.project.render_quality=export_quality.get()
            self.project.crf=engine.TEMPLATE_QUALITIES[export_quality.get()]
            self.project.render_pipeline=pipeline.get()
            self.project.render_sampling=ai_sampling.get()
            self._refresh_all()
            return True
        def save_settings():
            if not store_render_settings():return
            dialog.destroy()
            self.status_var.set('Export settings saved. Use Templates > Save Current Setup as Template to reuse them.')
        self._button(dialog,'SAVE SETTINGS WITHOUT EXPORT',save_settings,small=True).pack(fill='x',padx=20,pady=(0,4))
        def go():
            dest=filedialog.asksaveasfilename(parent=dialog,title='Export to MP4',defaultextension='.mp4',
                initialfile=Path(self.project_file).stem.replace('.cazy','')+'.mp4' if self.project_file else 'Cazy_Studio_Edit.mp4',
                filetypes=[('MP4 video','*.mp4')])
            if not dest:return
            if not store_render_settings():return
            dialog.destroy()
            self._start_export(dest,pipeline.get(),ai_sampling.get())
        self._button(dialog,'EXPORT MP4',go,True).pack(fill='x',padx=20,pady=5)

    def _start_export(self,path,pipeline='Standard editor',ai_sampling='Every output frame'):
        if self.exporting:return
        self.exporting=True
        self.export_cancel.clear()
        self._stop_preview_audio()
        self.play_btn.configure(text='▶  Play')
        self.export_window=tk.Toplevel(self)
        self.export_window.title('Rendering Cazy Studio Project  •  0%')
        self.export_window.geometry('620x270')
        self._export_meter=engine.ExportTimeEstimate(time.monotonic())
        self.export_window.configure(bg=CARD)
        self.export_window.transient(self)
        self.export_window.protocol('WM_DELETE_WINDOW',self.cancel_export)
        self._label(self.export_window,'RENDER IN PROGRESS',13,ACCENT2,True).pack(anchor='w',padx=20,pady=(19,10))
        self.export_message=self._label(self.export_window,'Preparing render…  0.0%',10,TEXT)
        self.export_message.pack(anchor='w',padx=20)
        self.export_bar=ttk.Progressbar(self.export_window,orient='horizontal',maximum=100,style='Cazy.Horizontal.TProgressbar')
        self.export_bar.pack(fill='x',padx=20,pady=(16,8))
        self.export_timing=self._label(self.export_window,'Elapsed 00:00  •  Remaining: estimating…',10,TEXT)
        self.export_timing.pack(anchor='w',padx=20,pady=(4,3))
        self.export_speed=self._label(self.export_window,'Progress rate: measuring…',9,MUTED)
        self.export_speed.pack(anchor='w',padx=20,pady=(0,8))
        self._button(self.export_window,'Cancel',self.cancel_export,small=True).pack(anchor='e',padx=20)
        self.status_var.set('Rendering editor video — 0.0%')
        self.export_window.lift()
        self.export_window.focus_set()
        if os.name=='nt':
            self.export_window.attributes('-topmost',True)
            self.export_window.after(450,
                lambda: self.export_window.attributes('-topmost',False)
                if self.export_window.winfo_exists() else None)
        render_project=copy.deepcopy(self.project)
        def worker():
            last=[0.0]
            def report(msg,cur,total):
                last[0]=max(last[0],min(100.,cur/max(1,total)*100))
                self.jobs.put(('progress',msg,last[0],time.monotonic()))
            try:
                result=_render_editor_pipeline(render_project,path,pipeline,ai_sampling,
                    report,self.export_cancel)
                self.jobs.put(('done',result))
            except Exception as exc:self.jobs.put(('error',str(exc)))
        threading.Thread(target=worker,daemon=True).start()

    def cancel_export(self):
        if not self.exporting:return
        self.export_cancel.set()
        self.status_var.set('Cancelling export...')

    def _poll_jobs(self):
        try:
            while True:
                msg=self.jobs.get_nowait()
                if msg[0]=='progress':
                    _,desc,pct,*stamp=msg
                    if self.exporting:
                        self._export_meter.observe(stamp[0] if stamp else time.monotonic(),pct)
                        pct=max(0.,min(100.,float(pct)))
                        self.export_message.config(text=f'{pct:.1f}%  •  {desc[:65]}')
                        self.export_window.title(f'Rendering Cazy Studio Project  •  {pct:.1f}%')
                        self.export_bar['value']=pct
                        self.status_var.set(f'Exporting: {pct:.1f}% — {desc}')
                elif msg[0] in ('done','error'):
                    self.exporting=False
                    if self.export_window.winfo_exists():self.export_window.destroy()
                    if msg[0]=='done':
                        path=msg[1]
                        self.status_var.set('Exported MP4: '+path)
                        if messagebox.askyesno('Export complete','Video exported successfully!\n\n'+path+'\n\nOpen the exported video?'):
                            if os.name=='nt':os.startfile(path)
                            else:subprocess.Popen(['xdg-open',path])
                    elif 'cancelled' in msg[1].lower():
                        self.status_var.set('Export cancelled.')
                    else:
                        messagebox.showerror('Export failed',msg[1][-1700:])
                        self.status_var.set('Export failed. Check error details.')
        except queue.Empty:
            pass
        if self.exporting and hasattr(self,'_export_meter'):
            elapsed,remaining,rate=self._export_meter.read(time.monotonic())
            eta=engine.export_clock(remaining) if remaining is not None else 'estimating…'
            if self.export_cancel.is_set():eta='cancelling…'
            self.export_timing.configure(text=f'Elapsed {engine.export_clock(elapsed)}  •  Remaining: {eta}')
            self.export_speed.configure(text=f'Progress rate: {rate:.1f}% / min  •  ETA approximate' if rate is not None else 'Progress rate: measuring…')
        self.after(110,self._poll_jobs)

    def on_close(self):
        if self.exporting:
            messagebox.showinfo('Export in progress','Cancel the export before exiting.')
            return
        if self._pending_resize is not None:
            self.after_cancel(self._pending_resize)
        if getattr(self,'_wave_poll',None) is not None:self.after_cancel(self._wave_poll)
        self._save_workspace()
        self.autodirector_view.save()
        self._invalidate_preview_audio()
        self.preview_decoder.close()
        self._fx_preview_worker.close()
        self.destroy()

class _MonitorFXWorker:
    """Latest-only background FX processing; no FFmpeg work on the Tk thread."""
    def __init__(self):
        self.jobs=queue.Queue(maxsize=1);self.results=queue.Queue(maxsize=1)
        self.stopped=threading.Event()
        self.thread=threading.Thread(target=self._loop,daemon=True);self.thread.start()

    @staticmethod
    def _put_latest(q,value):
        try:q.put_nowait(value)
        except queue.Full:
            try:q.get_nowait()
            except queue.Empty:pass
            try:q.put_nowait(value)
            except queue.Full:pass

    def submit(self,job):
        if not self.stopped.is_set():self._put_latest(self.jobs,job)

    def take(self):
        try:return self.results.get_nowait()
        except queue.Empty:return None

    def clear(self):
        for q in (self.jobs,self.results):
            try:
                while True:q.get_nowait()
            except queue.Empty:pass

    def close(self):
        self.stopped.set();self.clear()

    def _loop(self):
        with tempfile.TemporaryDirectory(prefix='cazy_monitor_fx_') as folder:
            while not self.stopped.is_set():
                try:epoch,serial,frame,caption,stack=self.jobs.get(timeout=.2)
                except queue.Empty:continue
                try:
                    rgb=frame.convert('RGB')
                    rgb.thumbnail((960,540),Image.Resampling.BILINEAR)
                    w=max(2,rgb.width//2*2);h=max(2,rgb.height//2*2)
                    if rgb.size!=(w,h):rgb=rgb.resize((w,h),Image.Resampling.BILINEAR)
                    pixels=quality_engine.visual_fx_preview_rgb(engine.get_ffmpeg(),rgb.tobytes(),w,h,stack,folder)
                    result=(epoch,serial,Image.frombytes('RGB',(w,h),pixels),caption,None)
                except Exception as exc:
                    result=(epoch,serial,frame,caption,str(exc))
                if not self.stopped.is_set():self._put_latest(self.results,result)


# ---- Normal Editor: accelerated timeline export / optional genuine AI enhancement ----
_EDITOR_RENDER_MODES=('NVIDIA Fast','AI Anime (Real-ESRGAN)','AI General (Real-ESRGAN)',
    'RIFE AI + Anime','Standard editor')

def _editor_encode_args(crf,hardware,master=False):
    if hardware:
        return ['-c:v','h264_nvenc','-preset','p4','-rc','vbr','-cq',
            str(12 if master else crf),'-b:v','0','-g','120','-bf','0']
    return ['-c:v','libx264','-preset','veryfast' if not master else 'fast',
            '-crf',str(12 if master else crf),'-g','120','-bf','0']


def _editor_cuda_eligible(clip,info,w,h,fps):
    """Only no-speed-change, matching-aspect, matching-rate sources use zero-copy CUDA."""
    return (clip.kind=='video' and abs(float(clip.speed)-1)<1e-6
        and int(info.width)*h==int(info.height)*w
        and abs(float(info.fps)-fps)<.01)


def _editor_clip_command(ff,clip,info,w,h,fps,frames,output,crf,hardware,
                         cuda=False,master=False):
    duration=frames/fps
    cmd=[str(ff),'-hide_banner','-loglevel','error','-nostdin','-y']
    if cuda:
        cmd+=['-hwaccel','cuda','-hwaccel_output_format','cuda']
    if clip.kind=='image':
        cmd+=['-loop','1','-framerate',str(fps)]
    else:
        cmd+=['-ss',f'{float(clip.start):.8f}']
    cmd+=['-i',str(clip.path),'-map','0:v:0','-an','-sn','-dn']
    if cuda:
        # No host download: keep decoded frames on GPU through scale and encode.
        vf=f'scale_cuda={w}:{h}:format=nv12:interp_algo=lanczos,setsar=1'
    else:
        speed=float(clip.speed) if clip.kind=='video' else 1.
        vf=(f'setpts=(PTS-STARTPTS)/{speed:.9g},fps={fps},'
            f'scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos,'
            f'pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,'
            f'tpad=stop_mode=clone:stop_duration={duration:.8f},format=yuv420p')
    cmd+=['-vf',vf,'-frames:v',str(frames),'-r',str(fps),'-fps_mode','cfr',
          *_editor_encode_args(crf,hardware,master)]
    if not cuda:cmd+=['-pix_fmt','yuv420p']
    cmd+=['-video_track_timescale','90000',str(output)]
    return cmd


def _editor_fast_render(project,output,report,cancel,master=False):
    """GPU-accelerated editor timeline; captions stay with the established renderer."""
    if getattr(project,'canvas_mode','black')=='blur' or any(str(getattr(c,'caption','')).strip() for c in project.clips):
        report('Canvas or captions detected — using compositing renderer',0,100)
        if getattr(project,'_cazy_music_segments',None) is not None or getattr(project,'_cazy_track_settings',None) is not None or getattr(project,'_cazy_detached_audio',None):
            return _render_editor_segmented_standard(project,str(output),report,cancel)
        return engine.render(project,str(output),report,cancel)
    w,h,fps=int(project.width),int(project.height),int(project.fps)
    if min(w,h,fps)<=0 or w%2 or h%2:raise ValueError('Invalid editor output dimensions or FPS')
    ff,hw,note=quality_engine._select_nvenc_ffmpeg(
        engine.get_ffmpeg(),'Auto / NVIDIA NVENC',
        status=lambda message:report(message,0,100),cancel=cancel)
    total=max(.001,float(project.duration))
    with tempfile.TemporaryDirectory(prefix='cazy_editor_gpu_') as scratch:
        folder=Path(scratch)
        inputs=[]
        elapsed=0.
        # Do not mix CPU and GPU codec configurations in a concat stream.
        # If a hardware encode fails, restart all segments on CPU.
        for hardware in ((True,False) if hw else (False,)):
            inputs=[];elapsed=0.
            try:
                for i,clip in enumerate(project.clips):
                    if cancel.is_set():raise RuntimeError('Cancelled by user.')
                    duration=float(clip.duration)
                    frames=round((elapsed+duration)*fps)-round(elapsed*fps)
                    if frames<=0:
                        elapsed+=duration;continue
                    info=engine.probe(clip.path)
                    part=folder/f'clip{i:05d}.mp4'
                    compatible=hardware and _editor_cuda_eligible(clip,info,w,h,fps)
                    modes=(True,False) if compatible else (False,)
                    for use_cuda in modes:
                        label=('CUDA decode/scale + NVENC' if use_cuda else
                            'NVENC + CPU filters' if hardware else 'CPU fallback')
                        report(f'{label} • clip {i+1}/{len(project.clips)}',80*elapsed/total,100)
                        try:
                            cmd=_editor_clip_command(ff,clip,info,w,h,fps,frames,part,
                                int(project.crf),hardware,use_cuda,master)
                            quality_engine._run(cmd,None,cancel,ffmpeg_duration=frames/fps,
                                ffmpeg_fps=fps,on_progress=lambda f,d,t,e=elapsed,n=duration,l=label:
                                    report(l,80*min(total,e+n*f)/total,100))
                            break
                        except RuntimeError:
                            if cancel.is_set() or not use_cuda:raise
                            report('CUDA path unavailable; keeping NVENC with CPU filters',80*elapsed/total,100)
                    if not part.is_file() or part.stat().st_size<512:
                        raise RuntimeError('Editor segment was not produced')
                    inputs.append(part);elapsed+=duration
                break
            except RuntimeError:
                if cancel.is_set() or not hardware:raise
                report('Hardware encoder failed; restarting timeline with CPU encoder',0,100)
        if not inputs:raise RuntimeError('Timeline contains no exportable frames')
        # Each segment shares dimensions, frame rate and codec options. All list
        # paths are generated internally and never contain user-supplied text.
        listing=folder/'concat.txt'
        listing.write_text(''.join("file '"+part.name+"'\n" for part in inputs),encoding='utf-8')
        report('Mixing gameplay + soundtrack',82,100)
        audio=_build_preview_audio(project,folder,cancel,ffmpeg=ff)
        report('Joining video and audio without re-encoding video',92,100)
        quality_engine._run([str(ff),'-hide_banner','-loglevel','error','-nostdin','-y',
            '-f','concat','-safe','1','-i',str(listing),'-i',str(audio),
            '-map','0:v:0','-map','1:a:0','-c:v','copy','-c:a','aac',
            '-b:a','320k','-movflags','+faststart','-t',f'{total:.8f}',str(output)],
            None,cancel,ffmpeg_duration=total,
            on_progress=lambda f,d,t:report('Muxing final MP4',92+7*f,100))
    if not Path(output).is_file() or Path(output).stat().st_size<512:
        raise RuntimeError('Editor output is missing')
    report('Complete',100,100)
    return str(output)


def _render_editor_segmented_standard(project,output,report,cancel):
    with tempfile.TemporaryDirectory(prefix='cazy_editor_music_') as temp:
        folder=Path(temp)
        video=folder/'video.mp4'
        bare=copy.deepcopy(project);bare.music_path=''
        engine.render(bare,str(video),lambda msg,cur,total:report(msg,85*cur/max(1,total),100),cancel)
        ff=engine.get_ffmpeg()
        audio=_build_preview_audio(project,folder,cancel,ffmpeg=ff)
        report('Mixing edited music clips',90,100)
        quality_engine._run([str(ff),'-hide_banner','-loglevel','error','-nostdin','-y','-i',str(video),'-i',str(audio),
            '-map','0:v:0','-map','1:a:0','-c:v','copy','-c:a','aac','-b:a','320k','-movflags','+faststart','-t',str(project.duration),str(output)],None,cancel)
        report('Complete',100,100)
        return str(output)


def _editor_ai_base_fps(project,probe):
    """Retain genuine source frames; interpolate only when target exceeds them."""
    target=int(project.fps)
    rates=[float(probe(c.path).fps)*float(c.speed) for c in project.clips
           if c.kind=='video']
    # Keep every source temporal sample up to the output rate. For mixed clips,
    # avoid reducing native high-FPS footage just to force interpolation.
    return min(target,max(1,round(max(rates,default=target))))


def _render_editor_ultra(project,output,mode,report,cancel):
    """Render each clip once to lossless FFV1, then encode final MP4 once."""
    for clip in project.clips:clip.validate()
    if not project.clips:raise ValueError('Add a video or image first.')
    if project.render_quality in engine.TIKTOK_BITRATES and (project.width,project.height,project.fps)!=(1080,1920,60):
        raise ValueError('TikTok export profiles require 1080 × 1920 at 60 FPS.')
    ff=engine.get_ffmpeg()
    if mode=='NVIDIA Fast':
        ff,hw,_=quality_engine._select_nvenc_ffmpeg(ff,'Auto / NVIDIA NVENC',
            status=lambda msg:report(msg,0,100),cancel=cancel)
    else:hw=False
    ff=str(ff)
    total=max(.001,float(project.duration));elapsed=0.
    output=str(Path(output).resolve())
    if any(os.path.normcase(output)==os.path.normcase(str(Path(c.path).resolve())) for c in project.clips):
        raise ValueError('Choose an output different from the original footage.')
    Path(output).parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='cazy_ultra_') as scratch:
        folder=Path(scratch);parts=[]
        for i,clip in enumerate(project.clips):
            if cancel.is_set():raise RuntimeError('Cancelled by user.')
            duration=clip.duration
            frames=round((elapsed+duration)*project.fps)-round(elapsed*project.fps)
            if frames>0:
                path=folder/f'clip{i:05d}.mkv'
                label=f'Lossless composition • clip {i+1}/{len(project.clips)}'
                report(label,70*elapsed/total,100)
                info=engine.probe(clip.path)
                motion_path=None
                motion=engine.vector_motion_active(project) and clip.kind=='video'
                if motion:
                    motion_path=folder/f'vector{i:05d}.mkv'
                    motion_label=f'Vector Motion Blur • clip {i+1}/{len(project.clips)}'
                    report(motion_label,70*elapsed/total,100)
                    quality_engine.render_vector_motion_clip(ff,project,clip,info,motion_path,frames,cancel,
                        progress=lambda f,e=elapsed,n=duration,l=motion_label:report(l,70*min(total,e+n*.65*f)/total,100))
                cmd=quality_engine.ultra_segment_command(ff,project,clip,info,folder,path,frames,i,motion_path)
                quality_engine._run(cmd,None,cancel,cwd=folder,ffmpeg_duration=frames/project.fps,
                    ffmpeg_fps=project.fps,on_progress=lambda f,d,t,e=elapsed,n=duration,l=label,m=motion:report(l,70*min(total,e+n*(.65+.35*f if m else f))/total,100))
                if motion_path:motion_path.unlink(missing_ok=True)
                parts.append((path,frames))
            elapsed+=duration
        if not parts:raise RuntimeError('No exportable frames.')
        listing=folder/'concat.txt'
        listing.write_text(''.join("file '"+p.name+"'\n"+f'duration {n/project.fps:.12f}\n' for p,n in parts),encoding='utf-8')
        report('Mixing audio',72,100)
        audio=_build_preview_audio(project,folder,cancel,ffmpeg=ff)
        frames=sum(n for _,n in parts)
        temp=folder/'final.mp4'
        for hardware in ((True,False) if hw else (False,)):
            try:
                report('Final H.264 encode • '+('NVENC HQ' if hardware else 'CPU x264 HQ'),76,100)
                cmd=[ff,'-hide_banner','-loglevel','error','-nostdin','-y','-f','concat','-safe','1',
                    '-i',str(listing),'-i',str(audio),'-map','0:v:0','-map','1:a:0',
                    '-r',str(project.fps),'-fps_mode','cfr',*quality_engine.ultra_encode_args(project,hardware),
                    '-frames:v',str(frames),'-c:a','aac','-b:a','192k','-ar','48000','-ac','2',
                    '-movflags','+faststart','-t',f'{frames/project.fps:.9f}',str(temp)]
                quality_engine._run(cmd,None,cancel,ffmpeg_duration=frames/project.fps,ffmpeg_fps=project.fps,
                    on_progress=lambda f,d,t:report('Final H.264 encode',76+23*f,100))
                break
            except RuntimeError:
                if cancel.is_set() or not hardware:raise
                report('NVENC HQ unavailable — using CPU x264 HQ',76,100)
        if not temp.is_file() or temp.stat().st_size<512:raise RuntimeError('No final video produced.')
        shutil.copy2(temp,output)
    report('Complete',100,100)
    return output


def _render_editor_pipeline(project,output,mode,sampling,report,cancel):
    if mode not in _EDITOR_RENDER_MODES:raise ValueError('Unknown editor processing pipeline')
    if mode in ('NVIDIA Fast','Standard editor'):
        return _render_editor_ultra(project,output,mode,report,cancel)
    if engine.vector_motion_active(project):raise ValueError('Vector Motion Blur currently requires NVIDIA Fast or Standard editor. Neural pipelines are not supported yet.')
    if project.render_quality in engine.TIKTOK_BITRATES:
        raise ValueError('Use NVIDIA Fast or Standard editor for TikTok bitrate profiles. Neural modes retain their existing render pipeline.')
    fx=getattr(project,'_cazy_visual_fx',[])
    if any(item.get('enabled',True) and float(item.get('amount',50))>0 for item in fx):
        return _render_editor_visual_fx(project,output,mode,sampling,report,cancel)
    if mode=='Standard editor':
        if getattr(project,'_cazy_music_segments',None) is not None or getattr(project,'_cazy_track_settings',None) is not None or getattr(project,'_cazy_detached_audio',None):
            return _render_editor_segmented_standard(project,output,report,cancel)
        return engine.render(project,output,report,cancel)
    if mode=='NVIDIA Fast':
        return _editor_fast_render(project,output,report,cancel)
    # Neural models are not bundled: fail explicitly rather than fake AI.
    addons=quality_engine.local_addons(Path(__file__).resolve().parent)
    if not addons.get('Real-ESRGAN'):
        raise RuntimeError('Install Real-ESRGAN using Quality Lab > AI Addons Setup.')
    target_fps=int(project.fps)
    render_project=copy.deepcopy(project)
    rife=(mode=='RIFE AI + Anime')
    if rife:
        render_project.fps=_editor_ai_base_fps(project,engine.probe)
        if render_project.fps<target_fps and not addons.get('RIFE'):
            raise RuntimeError('Install RIFE using Quality Lab > AI Addons Setup.')
    if cancel.is_set():raise RuntimeError('Cancelled by user.')
    # The existing renderer handles captions; use a high-quality master for
    # either base path. Source clips, settings, and current project are untouched.
    render_project.crf=12
    with tempfile.TemporaryDirectory(prefix='cazy_editor_neural_') as folder:
        master=Path(folder)/'timeline_master.mp4'
        _editor_fast_render(render_project,master,
            lambda msg,cur,total:report('Timeline master • '+msg,35*cur/max(1,total),100),
            cancel,master=True)
        upscaler='Real-ESRGAN General' if mode=='AI General (Real-ESRGAN)' else 'Real-ESRGAN Anime'
        method='RIFE AI' if rife and render_project.fps<target_fps else 'Native / Duplicate'
        if method=='RIFE AI' and target_fps not in quality_engine.TARGET_FPS:
            raise ValueError('RIFE export requires 30, 60, 120 or 240 FPS')
        if rife and method!='RIFE AI':
            report('Source already reaches target FPS — no unnecessary RIFE interpolation',35,100)
        opts=quality_engine.QualitySettings(resolution='Source',
            fps=target_fps if method=='RIFE AI' else 0,
            frame_method=method,upscale=upscaler,ai_speed=sampling,
            encoder='Auto / NVIDIA NVENC',quality='Maximum',fit='Fit / black bars',
            sharpen=0,saturation=100,contrast=100)
        return quality_engine.render_quality(str(master),str(output),opts,
            status=lambda msg:report(msg,35,100),cancel=cancel,
            progress=lambda pct,stage,done,total:report(stage,35+.65*pct,100))


def _render_editor_visual_fx(project,output,mode,sampling,report,cancel):
    stack=quality_engine.visual_fx_validate(project._cazy_visual_fx)
    bare=copy.deepcopy(project);bare._cazy_visual_fx=[]
    bare.crf=min(int(project.crf),12)
    with tempfile.TemporaryDirectory(prefix='cazy_editor_fx_') as folder:
        master=Path(folder)/'timeline.mp4'
        _render_editor_pipeline(bare,str(master),mode,sampling,
            lambda msg,cur,total:report('Timeline master • '+msg,70*cur/max(1,total),100),cancel)
        if cancel.is_set():raise RuntimeError('Cancelled by user.')
        report('Applying Visual FX stack',70,100)
        quality_engine.visual_fx_render(engine.get_ffmpeg(),str(master),str(output),stack,cancel,
            progress=lambda f,d,t:report('Visual FX • encoding',70+29*f,100),
            encoder='CPU x264' if mode=='Standard editor' else 'Auto / NVIDIA NVENC',crf=int(project.crf))
    report('Complete',100,100)
    return str(output)


# ---- Editor audio monitor (Windows native WAV playback, FFmpeg audio-only mix) ----
_PREVIEW_AUDIO_RATE=44100
_PREVIEW_AUDIO_FRAME_BYTES=4

def _preview_atempo(speed):
    speed=float(speed)
    if not .1<=speed<=4.0:raise ValueError('Unsupported clip speed')
    filters=[]
    while speed<.5:
        filters.append('atempo=0.5');speed*=2
    while speed>2:
        filters.append('atempo=2');speed/=2
    filters.append(f'atempo={speed:.9g}')
    return ','.join(filters)


def _preview_ffmpeg(command,cancel):
    if cancel.is_set():raise RuntimeError('Preview cancelled')
    with tempfile.TemporaryFile() as err:
        proc=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
            stderr=err,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:
            while proc.poll() is None:
                if cancel.wait(.05):
                    proc.kill()
                    raise RuntimeError('Preview cancelled')
            if proc.returncode:
                err.seek(0,2);err.seek(max(0,err.tell()-1200))
                raise RuntimeError(err.read().decode('utf-8','replace').strip() or 'FFmpeg audio mix failed')
        finally:
            if proc.poll() is None:proc.kill()
            proc.wait()


def _preview_zero_frames(out,frames,cancel):
    block=b'\0'*(4096*_PREVIEW_AUDIO_FRAME_BYTES)
    while frames:
        if cancel.is_set():raise RuntimeError('Preview cancelled')
        n=min(frames,4096)
        out.writeframesraw(block[:n*_PREVIEW_AUDIO_FRAME_BYTES])
        frames-=n


def _editor_wave_peaks(ff,path,start,duration):
    import array,sys
    cmd=[str(ff),'-hide_banner','-loglevel','error','-nostdin','-ss',str(start),'-i',str(path),
         '-t',str(duration),'-map','0:a:0','-vn','-ac','1','-ar','2000','-c:a','pcm_s16le','-f','s16le','-']
    p=subprocess.run(cmd,capture_output=True,timeout=20,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if p.returncode:return []
    samples=array.array('h');samples.frombytes(p.stdout[:len(p.stdout)//2*2])
    if sys.byteorder!='little':samples.byteswap()
    if not samples:return []
    count=min(180,len(samples))
    return [max((abs(x) for x in samples[i*len(samples)//count:(i+1)*len(samples)//count]),default=0)/32768. for i in range(count)]


def _editor_track_audio(project,name):
    item=getattr(project,'_cazy_track_settings',{}).get(name,{})
    vol=0. if item.get('mute',False) else max(0.,min(2.,float(item.get('volume',1.))))
    effects={'Bass boost':'bass=g=6','Voice clarity':'highpass=f=120,equalizer=f=2500:t=q:w=1:g=3',
             'Low-pass':'lowpass=f=3500','Compressor':'acompressor=threshold=0.125:ratio=3:attack=20:release=200'}
    return vol,effects.get(item.get('effect'),'')
    
def _build_preview_audio(project,folder,cancel,ffmpeg=None,probe=None):
    """Render only PCM audio; never render or modify source video files."""
    ff=str(ffmpeg or quality_engine._creative_ffmpeg())
    probe=probe or engine.probe
    folder=Path(folder)
    base=folder/'gameplay.wav'
    raw=folder/'clip.pcm'
    rate=_PREVIEW_AUDIO_RATE
    cursor=0.0
    video_gain,video_fx=_editor_track_audio(project,'video')
    game_gain,game_fx=_editor_track_audio(project,'gameplay')
    with wave.open(str(base),'wb') as out:
        out.setnchannels(2);out.setsampwidth(2);out.setframerate(rate)
        for clip in project.clips:
            if cancel.is_set():raise RuntimeError('Preview cancelled')
            duration=max(0.0,float(clip.duration))
            frames=round((cursor+duration)*rate)-round(cursor*rate)
            cursor+=duration
            if frames<=0:continue
            vol=max(0.0,float(clip.volume))*video_gain*game_gain
            if getattr(clip,'_cazy_audio_detached',False):vol=0.
            if clip.kind!='video' or not vol or not probe(clip.path).has_audio:
                _preview_zero_frames(out,frames,cancel)
                continue
            filters=','.join(x for x in (_preview_atempo(clip.speed),video_fx,game_fx,f'volume={vol:.9g}','apad') if x)
            _preview_ffmpeg([ff,'-hide_banner','-loglevel','error','-nostdin','-y',
                '-ss',f'{float(clip.start):.9f}','-i',str(clip.path),
                '-map','0:a:0','-vn','-sn','-dn','-af',filters,
                '-t',f'{frames/rate:.9f}','-ac','2','-ar',str(rate),
                '-c:a','pcm_s16le','-f','s16le',str(raw)],cancel)
            remaining=frames
            with raw.open('rb') as inp:
                while remaining:
                    if cancel.is_set():raise RuntimeError('Preview cancelled')
                    data=inp.read(min(remaining,16384)*_PREVIEW_AUDIO_FRAME_BYTES)
                    if not data:break
                    data=data[:len(data)//_PREVIEW_AUDIO_FRAME_BYTES*_PREVIEW_AUDIO_FRAME_BYTES]
                    if not data:break
                    out.writeframesraw(data)
                    remaining-=len(data)//_PREVIEW_AUDIO_FRAME_BYTES
            if remaining:_preview_zero_frames(out,remaining,cancel)
            raw.unlink(missing_ok=True)
    detached=getattr(project,'_cazy_detached_audio',[])
    if detached:
        base=Path(_mix_editor_music_segments(project,detached,base,folder,cancel,ff,cursor,rate,track='gameplay'))
    segments=getattr(project,'_cazy_music_segments',None)
    if segments is not None:
        return _mix_editor_music_segments(project,segments,base,folder,cancel,ff,cursor,rate)
    offset=max(0.0,float(project.music_offset))
    music_gain,music_fx=_editor_track_audio(project,'music')
    volume=max(0.0,float(project.music_volume))*music_gain
    if not project.music_path or not volume or offset>=cursor:
        return str(base)
    if not Path(project.music_path).is_file():raise FileNotFoundError('Background music file is missing')
    mixed=folder/'preview.wav'
    delay=round(offset*1000)
    graph=(f'[1:a:0]aresample={rate},aformat=channel_layouts=stereo,'+
           (music_fx+',' if music_fx else '')+f'volume={volume:.9g},adelay={delay}:all=1[m];'
           '[0:a:0][m]amix=inputs=2:duration=first:normalize=0[out]')
    _preview_ffmpeg([ff,'-hide_banner','-loglevel','error','-nostdin','-y',
        '-i',str(base),'-stream_loop','-1','-i',str(project.music_path),
        '-filter_complex',graph,'-map','[out]','-t',f'{cursor:.9f}',
        '-ac','2','-ar',str(rate),'-c:a','pcm_s16le',str(mixed)],cancel)
    base.unlink(missing_ok=True)
    return str(mixed)


def _mix_editor_music_segments(project,segments,base,folder,cancel,ff,cursor,rate,track='music'):
    gain,fx=_editor_track_audio(project,track)
    if not gain:return str(base)
    active=[m for m in segments if m['volume']>0 and m['position']<cursor and m['duration']>0]
    if not active:return str(base)
    # Mix sequentially to avoid command-line limits with many music cuts.
    current=base
    for i,m in enumerate(active):
        target=folder/f'{track}_mix_{i}.wav'
        length=min(m['duration'],cursor-m['position'])
        filters=[_preview_atempo(m.get('speed',1.)),f'atrim=duration={length:.9f}','asetpts=PTS-STARTPTS',
                 f'aresample={rate}','aformat=channel_layouts=stereo']
        if fx:filters.append(fx)
        filters.append(f"volume={m['volume']*gain:.9g}")
        fi=min(m['fade_in'],length);fo=min(m['fade_out'],m['duration'])
        if fi>0:filters.append(f'afade=t=in:d={fi:.9f}')
        if fo>0 and length>m['duration']-fo:filters.append(f"afade=t=out:st={m['duration']-fo:.9f}:d={fo:.9f}")
        filters.append(f"adelay={round(m['position']*1000)}:all=1")
        graph='[1:a:0]'+','.join(filters)+'[m];[0:a:0][m]amix=inputs=2:duration=first:normalize=0[out]'
        _preview_ffmpeg([ff,'-hide_banner','-loglevel','error','-nostdin','-y','-i',str(current),
            '-ss',f"{m['start']:.9f}",'-i',str(m['path']),'-filter_complex',graph,
            '-map','[out]','-t',f'{cursor:.9f}','-ac','2','-ar',str(rate),'-c:a','pcm_s16le',str(target)],cancel)
        if current!=base:current.unlink(missing_ok=True)
        current=target
    return str(current)


class _PreviewWavePlayer:
    """Native Windows MCI waveaudio; no pip packages, no external player window."""
    def __init__(self):
        self.alias='cazy_preview_'+str(id(self))
        self.is_open=False
        self.length=0
        self.api=None

    def _send(self,command):
        if self.api is None:
            self.api=ctypes.WinDLL('winmm')
            self.api.mciSendStringW.argtypes=[ctypes.c_wchar_p,ctypes.c_wchar_p,ctypes.c_uint,ctypes.c_void_p]
            self.api.mciSendStringW.restype=ctypes.c_uint
            self.api.mciGetErrorStringW.argtypes=[ctypes.c_uint,ctypes.c_wchar_p,ctypes.c_uint]
        result=ctypes.create_unicode_buffer(512)
        code=self.api.mciSendStringW(command,result,len(result),None)
        if code:
            self.api.mciGetErrorStringW(code,result,len(result))
            raise RuntimeError(result.value or f'Windows audio error {code}')
        return result.value

    def play(self,path,seconds):
        self.close()
        self._send(f'open "{path}" type waveaudio alias {self.alias}')
        self.is_open=True
        try:
            self._send(f'set {self.alias} time format milliseconds')
            self.length=int(self._send(f'status {self.alias} length'))
            pos=max(0,min(round(seconds*1000),max(0,self.length-1)))
            self._send(f'play {self.alias} from {pos}')
        except Exception:
            self.close()
            raise

    def position(self):
        if not self.is_open:return None
        try:
            pos=int(self._send(f'status {self.alias} position'))
            if pos>=self.length-25:
                return self.length/1000
            if self._send(f'status {self.alias} mode').lower()!='playing':
                self.close()
                return None
            return pos/1000
        except Exception:
            self.close()
            return None

    def close(self):
        if self.is_open:
            try:self._send(f'close {self.alias}')
            except Exception:pass
        self.is_open=False


# ---- Cazy AutoDirector explicit video library (v0.3.7) ----
# This lives in app.py to keep the existing v0.3.5 Update Center's safe-file
# whitelist compatible: no new install-time Python module is required.
_AUTODIRECTOR_MODES = ('Best Successful Attempts', 'Full Run')
_AUTODIRECTOR_VIDEO_EXTS = {'.mp4', '.mkv', '.mov', '.avi', '.webm', '.m4v'}
_AUTODIRECTOR_MUSIC_EXTS = {'.mp3', '.wav', '.m4a', '.flac', '.ogg', '.aac'}
_AUTODIRECTOR_MAX_JOBS = 500


def _autodirector_path():
    local = os.environ.get('LOCALAPPDATA')
    return (Path(local) / 'CazyStudio' if local else Path.home() / '.cazy_studio') / 'autodirector_queue.json'


def _autodirector_scan_cache_path(paths):
    """One cached review per ordered set of selected OBS recordings."""
    if not paths:
        raise ValueError('Select recordings before opening saved cuts')
    canonical=[os.path.normcase(os.path.abspath(str(p))) for p in paths]
    digest=hashlib.sha256(json.dumps(canonical,ensure_ascii=False).encode('utf-8')).hexdigest()[:24]
    return _autodirector_path().parent/'scan_cache'/('fullrun_'+digest+'.json')


def _autodirector_source_fingerprint(paths):
    """Reject stale timestamps when any source recording has been replaced."""
    result=[]
    for name in paths:
        p=Path(name)
        st=p.stat()
        result.append({'path':os.path.normcase(os.path.abspath(str(p))),
                       'size':st.st_size,'mtime_ns':st.st_mtime_ns})
    return result


def _autodirector_save_scan_cache(result, paths):
    """Persist OCR events and reviewer edits without touching source videos."""
    paths=list(paths)
    fingerprint=_autodirector_source_fingerprint(paths)
    if not isinstance(result,dict) or not isinstance(result.get('segments'),list):
        raise ValueError('Full Run data is incomplete')
    if len(result['segments'])>autodirector_fullrun.SEGMENT_MAX:
        raise ValueError('Too many saved cut segments')
    allowed={item['path'] for item in fingerprint}
    for segment in result['segments']:
        if (not isinstance(segment,dict) or
                os.path.normcase(os.path.abspath(str(segment.get('path','')))) not in allowed):
            raise ValueError('Saved cuts include an unselected recording')
    location=_autodirector_scan_cache_path(paths)
    location.parent.mkdir(parents=True,exist_ok=True)
    document={'schema':1,'source_fingerprint':fingerprint,
              'result':result}
    fd,tempname=tempfile.mkstemp(prefix='fullrun_',suffix='.tmp',dir=location.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as output:
            json.dump(document,output,indent=2,ensure_ascii=False,allow_nan=False)
            output.flush()
            os.fsync(output.fileno())
        os.replace(tempname,location)
    finally:
        if os.path.exists(tempname):
            os.unlink(tempname)
    return location


def _autodirector_load_scan_cache(paths):
    """Load the cached review only for the same, unmodified source files."""
    paths=list(paths)
    location=_autodirector_scan_cache_path(paths)
    if not location.is_file():
        raise FileNotFoundError('No saved Full Run scan for these recordings. Scan once first.')
    if location.stat().st_size>8_000_000:
        raise ValueError('Saved scan exceeds the allowed size. Scan again.')
    try:
        document=json.loads(location.read_text(encoding='utf-8'))
    except (OSError,ValueError) as exc:
        raise ValueError('Saved scan could not be opened: '+str(exc)) from exc
    if not isinstance(document,dict) or document.get('schema')!=1:
        raise ValueError('Saved scan has an unsupported format. Scan again.')
    try:
        fresh=_autodirector_source_fingerprint(paths)
    except OSError as exc:
        raise ValueError('Source recording is missing. Restore it to reuse saved cuts.') from exc
    if document.get('source_fingerprint')!=fresh:
        raise ValueError('Source recording changed since the scan. Scan again to refresh the cuts.')
    result=document.get('result')
    if not isinstance(result,dict) or not isinstance(result.get('segments'),list):
        raise ValueError('Saved cut data is incomplete. Scan again.')
    if len(result['segments'])>autodirector_fullrun.SEGMENT_MAX:
        raise ValueError('Saved cut data is oversized. Scan again.')
    allowed={item['path'] for item in fresh}
    for segment in result['segments']:
        if (not isinstance(segment,dict) or
                os.path.normcase(os.path.abspath(str(segment.get('path','')))) not in allowed):
            raise ValueError('Saved cuts reference a recording outside the selected queue.')
    if not isinstance(result.get('reports'),list):
        raise ValueError('Saved scan report is incomplete. Scan again.')
    return result


def _autodirector_defaults():
    return {
        'schema': 1, 'queue': [], 'music_folder': '', 'random_music': True,
        'avoid_repeats': True, 'mode': _AUTODIRECTOR_MODES[0],
        'visibility': 'Private', 'render_preset': '', 'recent_music': '', 'success_reference': '',
        'references': {}, 'ocr_path': '',
    }


def _autodirector_validate(state):
    if not isinstance(state, dict) or state.get('schema') != 1:
        raise ValueError('Unrecognized AutoDirector queue file format')
    jobs = state.get('queue')
    if not isinstance(jobs, list) or len(jobs) > _AUTODIRECTOR_MAX_JOBS:
        raise ValueError('AutoDirector queue is invalid or too large')
    if state.get('mode') not in _AUTODIRECTOR_MODES:
        raise ValueError('Unknown AutoDirector editing mode')
    if state.get('visibility') not in ('Private','Unlisted','Public'):
        raise ValueError('Unknown YouTube visibility setting')
    if not isinstance(state.get('music_folder'), str) or len(state['music_folder']) > 4096:
        raise ValueError('Invalid music folder')
    if not isinstance(state.get('render_preset'), str) or len(state['render_preset']) > 100:
        raise ValueError('Invalid render preset')
    if not isinstance(state.get('success_reference', ''), str) or len(state.get('success_reference', '')) > 4096:
        raise ValueError('Invalid completion screenshot path')
    if not isinstance(state.get('ocr_path',''),str) or len(state.get('ocr_path',''))>4096:
        raise ValueError('Invalid OCR executable path')
    autodirector_fullrun.normalize_references(state.get('references',{}),
                                                 state.get('success_reference',''))
    if not isinstance(state.get('recent_music'), str) or len(state['recent_music']) > 4096:
        raise ValueError('Invalid previously selected song')
    if not isinstance(state.get('random_music'), bool) or not isinstance(state.get('avoid_repeats'), bool):
        raise ValueError('Invalid music playback options')
    seen=set()
    for job in jobs:
        if not isinstance(job, dict) or not isinstance(job.get('path'), str) or len(job['path']) > 4096:
            raise ValueError('Invalid AutoDirector video entry')
        if not isinstance(job.get('music',''), str) or len(job['music']) > 4096:
            raise ValueError('Invalid AutoDirector music entry')
        if job.get('status') not in ('Queued','Prepared'):
            raise ValueError('Unknown AutoDirector queue status')
        key=os.path.normcase(os.path.abspath(job['path']))
        if key in seen:raise ValueError('Duplicate AutoDirector video in queue')
        seen.add(key)
    return state


def _autodirector_load(path=None):
    path=Path(path) if path is not None else _autodirector_path()
    if not path.is_file():return _autodirector_defaults()
    try:
        data=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError) as exc:
        raise ValueError(f'Cannot read AutoDirector queue: {exc}') from exc
    return _autodirector_validate(data)


def _autodirector_save(state,path=None):
    state=_autodirector_validate(state)
    path=Path(path) if path is not None else _autodirector_path()
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix='autodirector_',suffix='.tmp',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as out:
            json.dump(state,out,indent=2,ensure_ascii=False)
            out.flush();os.fsync(out.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)
    return path


def _autodirector_add(state,files):
    seen={os.path.normcase(os.path.abspath(job['path'])) for job in state['queue']}
    new=0
    for item in files:
        p=Path(item)
        key=os.path.normcase(os.path.abspath(p))
        if p.suffix.lower() not in _AUTODIRECTOR_VIDEO_EXTS or not p.is_file() or key in seen:
            continue
        if len(state['queue']) >= _AUTODIRECTOR_MAX_JOBS:break
        state['queue'].append({'path':str(p.resolve()),'status':'Queued','music':''})
        seen.add(key);new+=1
    return new


def _autodirector_tracks(folder):
    if not folder or not Path(folder).is_dir():return []
    try:
        return sorted((str(p) for p in Path(folder).iterdir()
                       if p.is_file() and p.suffix.lower() in _AUTODIRECTOR_MUSIC_EXTS),key=str.casefold)
    except OSError:
        return []


def _editor_choose_random_track(folder,current='',recent='',avoid_repeats=True,chooser=None):
    """Use AutoDirector's exact library; exclude current/recent if alternatives exist."""
    tracks=_autodirector_tracks(folder)
    if not tracks:
        raise ValueError('No compatible music files found in:\n'+str(folder))
    def key(path):
        return os.path.normcase(os.path.abspath(path)) if path else ''
    candidates=tracks
    if avoid_repeats and len(tracks)>1:
        without_current=[p for p in tracks if key(p)!=key(current)]
        candidates=without_current or tracks
        without_recent=[p for p in candidates if key(p)!=key(recent)]
        candidates=without_recent or candidates
    return (chooser or random.choice)(candidates)


def _autodirector_prepare(state,chooser=None):
    """Assign songs to queued jobs; never edits/render/uploads footage."""
    chooser=chooser or random.choice
    tracks=_autodirector_tracks(state['music_folder']) if state['random_music'] else []
    last=state.get('recent_music','')
    count=0
    for job in state['queue']:
        if state['random_music'] and tracks:
            picks=[song for song in tracks if song!=last] if state['avoid_repeats'] and len(tracks)>1 else tracks
            job['music']=chooser(picks)
            last=job['music']
        else:job['music']=''
        job['status']='Prepared'
        count+=1
    state['recent_music']=last
    return count


def _autodirector_choose_export_music(state, source='', chooser=None):
    """Select one track at export time, not just during Assign Music.

    The Full Run receives exactly one track, looped across the assembled MP4.
    Existing no-music projects still render without music when no music folder
    has ever been selected.
    """
    if state.get('random_music',False):
        folder=state.get('music_folder','')
        if not folder:
            return ''
        tracks=_autodirector_tracks(folder)
        if not tracks:
            raise ValueError(
                'Random background music is enabled, but no supported audio '
                'tracks were found in the selected folder:\n'+str(folder)+
                '\nChoose a folder containing MP3/WAV/M4A/FLAC tracks '
                'or disable Random song for each video.')
        last=state.get('recent_music','')
        candidates=([track for track in tracks if track!=last]
                    if state.get('avoid_repeats',False) and len(tracks)>1
                    else tracks)
        return (chooser or random.choice)(candidates)
    # Preserve older explicit/prepared assignments when random mode is disabled.
    if source:
        return next((job.get('music','') for job in state.get('queue',())
                     if job.get('path')==source and job.get('music','')), '')
    return next((job.get('music','') for job in state.get('queue',())
                 if job.get('music','')), '')


class AutoDirectorView(tk.Frame):
    """Simple, explicit local video selection for the AutoDirector pipeline.

    Only user-selected files enter this library. The original files are never
    copied, moved, edited or deleted by library operations. This stage plans
    the queue and music; it does not cut footage, render or publish videos.
    """
    def __init__(self, parent):
        super().__init__(parent, bg=BG)
        try:
            self.state = _autodirector_load()
        except ValueError as exc:
            self.state = _autodirector_defaults()
            messagebox.showwarning('AutoDirector library', str(exc), parent=self.winfo_toplevel())
        self.mode_var = tk.StringVar(value=self.state['mode'])
        self.music_var = tk.StringVar(value=self.state['music_folder'])
        self.random_var = tk.BooleanVar(value=self.state['random_music'])
        self.avoid_var = tk.BooleanVar(value=self.state['avoid_repeats'])
        self.preset_var = tk.StringVar(value=self.state.get('render_preset', ''))
        self.ocr_var = tk.StringVar(value=self.state.get('ocr_path',''))
        self._full_run_result = None
        self._active_review_signature = None
        self._auto_busy = False
        self._auto_messages = queue.Queue()
        self._auto_cancel = threading.Event()
        self._review_window = None
        self.status_var = tk.StringVar(value='Ready. Choose the exact recordings you want AutoDirector to use.')
        self.scan_progress_var = tk.DoubleVar(value=0.0)
        self.scan_state_var = tk.StringVar(value='SCAN STATUS: Ready')
        self.scan_detail_var = tk.StringVar(value='When scanning, live progress, current video time and triggers appear here.')
        self._scan_started = None
        self._scan_last_update = None
        self._scan_last_fraction = 0.0
        self._render_started = None
        self.detail_var = tk.StringVar(value='Select a recording to see its location and preview it.')
        self._make_view()
        self.refresh()
        self._show_saved_scan_status()
        self.after(120, self._poll_auto_messages)

    def _label(self, parent, text, size=10, color=TEXT, bold=False):
        return tk.Label(parent, text=text, bg=parent.cget('bg'), fg=color, anchor='w',
                        font=('Segoe UI', size, 'bold' if bold else 'normal'))

    def _button(self, parent, text, callback, primary=False):
        return tk.Button(parent, text=text, command=callback,
                         bg=ACCENT if primary else CARD2,
                         fg='#0d0f18' if primary else TEXT,
                         activebackground='#b99fff' if primary else BORDER,
                         activeforeground='#0d0f18' if primary else TEXT,
                         relief='flat', borderwidth=0, padx=11, pady=8,
                         cursor='hand2', font=('Segoe UI', 9, 'bold'))

    def _check(self, parent, text, variable):
        return tk.Checkbutton(parent, text=text, variable=variable, command=self.save,
                              bg=CARD, fg=TEXT, activebackground=CARD,
                              activeforeground=TEXT, selectcolor=CARD2,
                              highlightthickness=0, anchor='w', font=('Segoe UI', 9))

    def _make_view(self):
        top = tk.Frame(self, bg=BG)
        top.pack(fill='x', padx=18, pady=(15, 8))
        self._label(top, 'CAZY AUTODIRECTOR', 19, ACCENT, True).pack(side='left')
        self._label(top, 'Select videos  →  Scan gameplay  →  Review cuts', 10, MUTED).pack(side='left', padx=18)
        self._button(top, 'Save Library', self.save).pack(side='right')
        self._button(top, '✦ CREATIVE LAB — ALL FEATURES',
                     self.open_creative_lab, True).pack(side='right',padx=(0,7))
        self._button(top, '✦ HIGHLIGHT FINDER (BETA)',
                     self.open_highlight_finder, True).pack(side='right',padx=(0,8))

        note = tk.Frame(self, bg='#172337', highlightbackground=BORDER, highlightthickness=1)
        note.pack(fill='x', padx=18, pady=(0, 10))
        tk.Label(note, bg='#172337', fg=ACCENT2, anchor='w',
                 text='LOCAL WORKSPACE  •  ONLY videos YOU add are included. Only selected videos are scanned. '
                      'Original recordings stay untouched. Music Hunter is an optional online tool; no publishing.',
                 font=('Segoe UI', 9, 'bold'), wraplength=1250, justify='left').pack(fill='x', padx=12, pady=9)

        pane = tk.PanedWindow(self, orient='horizontal', bg=BG,
                             sashwidth=8, sashrelief='flat', bd=0)
        pane.pack(fill='both', expand=True, padx=18, pady=(0, 10))
        library = tk.Frame(pane, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        options = tk.Frame(pane, bg=CARD, highlightbackground=BORDER,
                           highlightthickness=1, width=365)
        pane.add(library, minsize=475, stretch='always')
        pane.add(options, minsize=340, stretch='never')

        self._label(library, '1  YOUR SELECTED VIDEOS', 13, ACCENT2, True).pack(
            anchor='w', padx=15, pady=(15, 4))
        self._label(library, 'Add the exact OBS recordings you want. No folder scanning.',
                    9, MUTED).pack(anchor='w', padx=15, pady=(0, 9))
        actions = tk.Frame(library, bg=CARD)
        actions.pack(fill='x', padx=13, pady=(0, 9))
        self._button(actions, '+ ADD VIDEOS', self.add_files, True).pack(side='left', padx=(0, 6))
        self._button(actions, 'Preview', self.preview_selected).pack(side='left', padx=(0, 6))
        self._button(actions, 'Remove', self.remove).pack(side='left', padx=(0, 6))
        self._button(actions, '↑', lambda: self.move(-1)).pack(side='left', padx=(0, 4))
        self._button(actions, '↓', lambda: self.move(1)).pack(side='left')
        self._button(actions, 'Clear List', self.clear_all).pack(side='right')

        self.empty_hint = tk.Label(library,
            text='No recordings selected yet.  Click + ADD VIDEOS to choose your clips.',
            bg=CARD2, fg=MUTED, font=('Segoe UI', 10), pady=14)
        self.empty_hint.pack(fill='x', padx=12, pady=(0, 8))
        tree_shell = tk.Frame(library, bg=CARD)
        tree_shell.pack(fill='both', expand=True, padx=12, pady=(0, 8))
        self.tree = ttk.Treeview(tree_shell,
                                 columns=('number', 'file', 'state', 'music'),
                                 show='headings', selectmode='browse')
        self.tree.heading('number', text='#')
        self.tree.heading('file', text='SELECTED RECORDING')
        self.tree.heading('state', text='READY?')
        self.tree.heading('music', text='MUSIC')
        self.tree.column('number', width=35, anchor='center', stretch=False)
        self.tree.column('file', width=275, anchor='w')
        self.tree.column('state', width=105, anchor='w', stretch=False)
        self.tree.column('music', width=155, anchor='w')
        self.tree.tag_configure('missing', foreground=RED)
        self.tree.pack(side='left', fill='both', expand=True)
        scrollbar = ttk.Scrollbar(tree_shell, orient='vertical', command=self.tree.yview)
        scrollbar.pack(side='right', fill='y')
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.bind('<Delete>', lambda event: self.remove())
        self.tree.bind('<Double-1>', lambda event: self.preview_selected())
        self.tree.bind('<<TreeviewSelect>>', lambda event: self._update_details())

        info = tk.Frame(library, bg=CARD)
        info.pack(fill='x', padx=14, pady=(0, 7))
        self.count_label = self._label(info, '0 videos selected', 10, ACCENT2, True)
        self.count_label.pack(side='left')
        self._label(info, 'Double-click to preview', 9, MUTED).pack(side='right')
        tk.Label(library, textvariable=self.detail_var, bg=CARD,
                 fg=MUTED, anchor='w', font=('Segoe UI', 9),
                 wraplength=650, justify='left').pack(fill='x', padx=14, pady=(0, 9))

        # Keep the actual scan progress directly ABOVE the scan button,
        # not inside the app-level footer which is often off-screen.
        progress_panel = tk.Frame(library, bg=CARD2, highlightbackground=BORDER,
                                  highlightthickness=1)
        progress_panel.pack(fill='x', padx=14, pady=(0, 8))
        tk.Label(progress_panel, textvariable=self.scan_state_var, bg=CARD2,
                 fg=ACCENT2, font=('Segoe UI', 10, 'bold'),
                 anchor='w').pack(fill='x', padx=10, pady=(7, 3))
        self.scan_bar = ttk.Progressbar(progress_panel, orient='horizontal',
                                        mode='determinate', maximum=100,
                                        variable=self.scan_progress_var)
        self.scan_bar.pack(fill='x', padx=10, pady=(0, 4), ipady=2)
        tk.Label(progress_panel, textvariable=self.scan_detail_var, bg=CARD2,
                 fg=TEXT, font=('Segoe UI', 9), anchor='w',
                 justify='left', wraplength=850).pack(fill='x', padx=10,
                                                      pady=(0, 8))

        bottom = tk.Frame(library, bg=CARD)
        bottom.pack(fill='x', padx=14, pady=(0, 14))
        self._label(bottom, 'OCR triggers + 2-second pre-roll for each half',
                    9, MUTED).pack(side='left', pady=8)
        self._button(bottom, 'SCAN AGAIN (OCR)', self.scan_selected).pack(side='right')
        self._button(bottom, 'REVIEW SAVED CUTS', self.reopen_saved_full_run, True).pack(side='right',padx=(0,7))
        self._button(bottom, 'Assign Music', self.prepare).pack(side='right', padx=(0, 7))
        self._button(bottom, 'Cancel Job', self.cancel_full_run_job).pack(side='right', padx=(0, 7))
        self._button(bottom, 'Error Log', self.open_last_render_error).pack(side='right', padx=(0, 7))

        self._label(options, '2  EDITING PLAN', 13, ACCENT2, True).pack(
            anchor='w', padx=15, pady=(16, 5))
        self._label(options, 'What should AutoDirector keep?', 9, MUTED).pack(
            anchor='w', padx=15, pady=(0, 4))
        self._combo(options, self.mode_var, _AUTODIRECTOR_MODES).pack(
            fill='x', padx=15, pady=(0, 7))
        self._label(options, 'Full Run joins ALL successful halves into ONE MP4.', 9, ACCENT2).pack(anchor='w', padx=15, pady=(0, 7))
        self._label(options, 'Text OCR detection — review your cuts before rendering.',
                    9, YELLOW).pack(anchor='w', padx=15, pady=(0, 12))

        self._label(options, 'MUSIC', 11, ACCENT2, True).pack(
            anchor='w', padx=15, pady=(0, 5))
        folder = tk.Frame(options, bg=CARD)
        folder.pack(fill='x', padx=15)
        tk.Entry(folder, textvariable=self.music_var, bg=CARD2, fg=TEXT,
                 relief='flat', insertbackground=TEXT, state='readonly',
                 readonlybackground=CARD2).pack(side='left', fill='x',
                                                expand=True, padx=(0, 6), ipady=6)
        self._button(folder, 'Choose Folder', self.choose_music).pack(side='right')
        self._check(options, 'Random song for each video', self.random_var).pack(
            anchor='w', padx=15, pady=(8, 0))
        self._check(options, 'No back-to-back repeats', self.avoid_var).pack(
            anchor='w', padx=15)
        self._button(options, '♫ MUSIC HUNTER (BETA)', self.open_music_hunter, True).pack(
            fill='x', padx=15, pady=(7, 3))
        self.music_count = self._label(options, 'No music selected', 9, MUTED)
        self.music_count.pack(anchor='w', padx=15, pady=(3, 11))

        self._label(options, 'RENDER PRESET', 11, ACCENT2, True).pack(
            anchor='w', padx=15, pady=(0, 4))
        self._label(options, 'Use your existing Quality Lab preset', 9, MUTED).pack(
            anchor='w', padx=15)
        self.preset_combo = self._combo(options, self.preset_var,
                                       ('Use last-used settings',))
        self.preset_combo.pack(fill='x', padx=15, pady=(4, 4))
        self.preset_combo.bind('<<ComboboxSelected>>', self.on_saved_preset_change)
        self._button(options, 'Reload Saved Presets', self.reload_presets).pack(anchor='w', padx=15, pady=(0, 4))
        self._button(options, 'View / Edit Saved Recipe in Quality Lab',
                     self.open_selected_preset_in_quality_lab).pack(anchor='w', padx=15, pady=(0, 4))
        self.preset_hint = self._label(options, 'Loading named presets...', 9, MUTED)
        self.preset_hint.pack(anchor='w', padx=15, pady=(0, 4))
        self.recipe_details_var = tk.StringVar(value='Choose a saved recipe to preview its settings.')
        tk.Label(options, textvariable=self.recipe_details_var, bg=CARD2, fg=TEXT,
                 font=('Segoe UI', 9), anchor='w', justify='left',
                 wraplength=310, padx=10, pady=8).pack(fill='x', padx=15, pady=(0, 10))
        self._label(options, 'ABYSS TEXT DETECTION', 11, ACCENT2, True).pack(anchor='w', padx=15, pady=(0, 5))
        self._label(options, 'Reads game text locally; screenshots are no longer needed.',
                    9, MUTED).pack(anchor='w', padx=15, pady=(0, 5))
        controls=tk.Frame(options,bg=CARD)
        controls.pack(fill='x',padx=15)
        self._button(controls, 'Locate Tesseract OCR', self.choose_ocr_engine).pack(side='left')
        self._button(controls, 'Install Help', self.ocr_install_help).pack(side='left',padx=6)
        self.ocr_hint = self._label(options, 'Checking local text recognition...', 9, MUTED)
        self.ocr_hint.pack(anchor='w', padx=15, pady=(4, 8))

        review = tk.Frame(options, bg=CARD2)
        review.pack(fill='x', padx=14, pady=(1, 12))
        tk.Label(review, text='3  REVIEW CUT + EXPORT LOCALLY', bg=CARD2,
                 fg=ACCENT2, anchor='w', font=('Segoe UI', 10, 'bold')).pack(
                     fill='x', padx=10, pady=(10, 5))
        tk.Label(review, text='Final video  •  Thumbnail  •  Title',
                 bg=CARD2, fg=TEXT, anchor='w',
                 font=('Segoe UI', 9)).pack(fill='x', padx=10, pady=(0, 5))
        tk.Label(review, text='Edit start/end timestamps first. YouTube is disabled.',
                 bg=CARD2, fg=MUTED, anchor='w', justify='left', wraplength=290,
                 font=('Segoe UI', 9)).pack(fill='x', padx=10, pady=(0, 10))

        footer = tk.Frame(self, bg=BG)
        footer.pack(fill='x', padx=18, pady=(0, 12))
        self._label(footer, 'FULL RUN: scan selected recordings → review chamber halves → ONE finished MP4. No uploads.',
                    9, ACCENT2, True).pack(anchor='w')
        tk.Label(footer, textvariable=self.status_var, bg=BG, fg=MUTED,
                 anchor='w', font=('Segoe UI', 9), wraplength=1150,
                 justify='left').pack(fill='x', pady=(4, 0))

    def _combo(self, parent, var, values):
        widget = ttk.Combobox(parent, textvariable=var, state='readonly',
                              values=list(values), style='Field.TCombobox')
        widget.bind('<<ComboboxSelected>>', lambda event: self.save())
        return widget

    def refresh(self):
        selected = self.tree.selection()
        index = int(selected[0]) if selected else -1
        for row in self.tree.get_children():
            self.tree.delete(row)
        missing = 0
        for i, job in enumerate(self.state['queue']):
            exists = Path(job['path']).is_file()
            if not exists:
                missing += 1
            label = job['status'] if exists else 'MISSING FILE'
            self.tree.insert('', tk.END, iid=str(i),
                             values=(i + 1, Path(job['path']).name, label,
                                     Path(job['music']).name if job['music'] else '—'),
                             tags=() if exists else ('missing',))
        if 0 <= index < len(self.state['queue']):
            self.tree.selection_set(str(index))
        n = len(self.state['queue'])
        info = f'{n} video' + ('s' if n != 1 else '') + ' selected'
        if missing:
            info += f'  •  {missing} missing'
        self.count_label.configure(text=info, fg=RED if missing else ACCENT2)
        if n:
            self.empty_hint.pack_forget()
        elif not self.empty_hint.winfo_manager():
            self.empty_hint.pack(fill='x', padx=12, pady=(0, 8),
                                 before=self.tree.master)
        self.music_count.configure(
            text=f'{len(_autodirector_tracks(self.music_var.get()))} available songs')
        try:
            presets = quality_engine.load_preferences().get('presets', {})
            names = ['Use last-used settings'] + sorted(presets)
        except (OSError, ValueError):
            names = ['Use last-used settings']
        self.preset_combo.configure(values=names)
        if self.preset_var.get() not in names:
            self.preset_var.set(names[0])
        self.preset_hint.configure(text=f'{len(names)-1} saved Quality Lab presets')
        self.update_saved_recipe_details()
        executable=quality_engine._cazy_tesseract(self.ocr_var.get())
        self.ocr_hint.configure(
            text='OCR ready: '+Path(executable).name if executable
            else 'OCR not installed: locate tesseract.exe')
        self._update_details()

    def _selected(self):
        selected = self.tree.selection()
        return int(selected[0]) if selected else -1

    def _update_details(self):
        i = self._selected()
        if i < 0:
            self.detail_var.set('Select a recording to see its location and preview it.')
            return
        path = Path(self.state['queue'][i]['path'])
        if path.is_file():
            try:
                size = f'{path.stat().st_size / (1024 ** 2):,.1f} MB'
            except OSError:
                size = 'Size unavailable'
            self.detail_var.set(f'{size}   •   {path}')
        else:
            self.detail_var.set(f'Missing file: {path}. Remove it and add its new location.')

    def save(self):
        self.state['music_folder'] = self.music_var.get()
        self.state['random_music'] = self.random_var.get()
        self.state['avoid_repeats'] = self.avoid_var.get()
        self.state['mode'] = self.mode_var.get()
        self.state['render_preset'] = self.preset_var.get()
        self.state['ocr_path'] = self.ocr_var.get()
        # Legacy visibility setting remains in existing saved queues for
        # compatibility, but there is no publishing UI or publishing action.
        try:
            _autodirector_save(self.state)
        except (ValueError, OSError) as exc:
            messagebox.showerror('Save video library', str(exc), parent=self)
            return False
        return True

    def add_files(self):
        files = filedialog.askopenfilenames(
            parent=self, title='Choose ONLY the recordings to process',
            filetypes=[('Video recordings', '*.mp4 *.mkv *.mov *.avi *.webm *.m4v'),
                       ('All files', '*.*')])
        if not files:
            return
        added = _autodirector_add(self.state, files)
        if added:
            self.save()
            self.refresh()
            self.tree.selection_set(str(len(self.state['queue']) - 1))
            self.tree.see(str(len(self.state['queue']) - 1))
            self._update_details()
            self.status_var.set(f'Added {added} recording(s). Only these selected files are in your library.')
        else:
            self.status_var.set('No new videos added. Files may already be selected or unsupported.')

    def preview_selected(self):
        i = self._selected()
        if i < 0:
            messagebox.showinfo('Preview video', 'Select a recording from the list first.', parent=self)
            return
        path = self.state['queue'][i]['path']
        if not Path(path).is_file():
            messagebox.showerror('Video not found', 'The selected video was moved or deleted. '
                                 'Remove it and add its new location.', parent=self)
            return
        try:
            if os.name == 'nt':
                os.startfile(path)
            else:
                import sys
                subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', path])
        except (OSError, AttributeError) as exc:
            messagebox.showerror('Could not preview video', str(exc), parent=self)

    def clear_all(self):
        if not self.state['queue']:
            return
        if not messagebox.askyesno('Clear selected videos',
                                   'Remove every recording from the AutoDirector list?\n\n'
                                   'Your original video files will NOT be deleted.',
                                   parent=self):
            return
        n = len(self.state['queue'])
        self.state['queue'].clear()
        self.save()
        self.refresh()
        self.status_var.set(f'Removed {n} recordings from the list. Original videos are untouched.')

    def remove(self):
        i = self._selected()
        if i < 0:
            return
        name = Path(self.state['queue'][i]['path']).name
        self.state['queue'].pop(i)
        self.save()
        self.refresh()
        if self.state['queue']:
            self.tree.selection_set(str(min(i, len(self.state['queue']) - 1)))
        self._update_details()
        self.status_var.set(f'Removed {name} from AutoDirector only. Original file untouched.')

    def move(self, delta):
        i = self._selected()
        j = i + delta
        if i < 0 or j < 0 or j >= len(self.state['queue']):
            return
        q = self.state['queue']
        q[i], q[j] = q[j], q[i]
        self.save()
        self.refresh()
        self.tree.selection_set(str(j))
        self.tree.see(str(j))
        self._update_details()

    def open_creative_lab(self):
        existing=getattr(self,'_creative_lab_window',None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return
        self._creative_lab_window=CreativeLabWindow(self)

    def open_highlight_finder(self):
        existing=getattr(self,'_highlight_finder_window',None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return
        self._highlight_finder_window=HighlightFinderWindow(self)

    def open_music_hunter(self):
        existing=getattr(self,'_music_hunter_window',None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return
        self._music_hunter_window=MusicHunterWindow(self)

    def choose_music(self):
        folder = filedialog.askdirectory(parent=self, title='Choose your music collection')
        if not folder:
            return
        self.music_var.set(folder)
        self.save()
        self.refresh()
        self.status_var.set(
            f'Music collection selected: {len(_autodirector_tracks(folder))} compatible songs.')

    def prepare(self):
        if not self.state['queue']:
            messagebox.showinfo('No selected videos',
                                'Click + ADD VIDEOS and choose at least one recording.',
                                parent=self)
            return
        missing = [Path(job['path']).name for job in self.state['queue']
                   if not Path(job['path']).is_file()]
        if missing:
            messagebox.showerror('Missing recordings',
                                 f'{len(missing)} selected video(s) could not be found.\n\n'
                                 'Remove missing entries and re-add them at their current location.',
                                 parent=self)
            return
        if self.random_var.get() and not _autodirector_tracks(self.music_var.get()):
            if not messagebox.askyesno('No music tracks',
                                       'No compatible music files were found. '
                                       'Prepare the selected videos without music?', parent=self):
                return
        if not self.save():
            return
        count = _autodirector_prepare(self.state)
        self.save()
        self.refresh()
        self.status_var.set(
            f'{count} selected video(s) prepared with local music assignments. '
            'Choose a selected video and click SCAN SELECTED VIDEO to test detection.')


    def on_saved_preset_change(self, event=None):
        self.save()
        self.update_saved_recipe_details()

    def update_saved_recipe_details(self):
        try:
            selected = self.preset_var.get()
            recipe = quality_engine.resolve_saved_render_preset(selected)
            self.recipe_details_var.set(
                f'{selected or "Use last-used settings"}\n'
                f'{recipe.resolution}  |  '
                f'{recipe.fps if recipe.fps else "Source"} FPS\n'
                f'{recipe.upscale}  |  {recipe.frame_method}\n'
                f'{recipe.encoder}  |  {recipe.quality}')
        except (OSError, ValueError) as exc:
            self.recipe_details_var.set('Cannot read saved preset: ' + str(exc))

    def open_selected_preset_in_quality_lab(self):
        name = self.preset_var.get()
        i = self._selected()
        source_path = self.state['queue'][i]['path'] if i >= 0 else None
        self.winfo_toplevel().open_quality_lab(selected_preset=name,source_path=source_path)

    def reload_presets(self):
        previous = self.preset_var.get()
        self.refresh()
        if previous != self.preset_var.get():
            self.save()
        self.status_var.set(f'Quality Lab presets loaded: {len(self.preset_combo["values"])-1}. '
                            'Choose your saved recipe in the Render Preset dropdown.')

    def choose_success_reference(self):
        sample = filedialog.askopenfilename(
            parent=self, title='Select a screenshot showing the Genshin completion screen',
            filetypes=[('Images', '*.png *.jpg *.jpeg *.bmp')])
        if sample:
            self.state['success_reference'] = str(Path(sample).resolve())
            self.save()
            self.refresh()
            self.status_var.set('Example success screenshot selected for future scans.')

    def scan_selected(self):
        if self.mode_var.get() == 'Full Run':
            self.scan_entire_full_run()
            return
        messagebox.showinfo(
            'Text detection',
            'Text-based Abyss detection currently runs in Full Run mode.\n'
            'Select Full Run to cut both halves and join every completed chamber.',
            parent=self)

    def _begin_auto_render(self, description):
        """Make render status visible in the scan/render panel before the first frame."""
        self._render_started = time.monotonic()
        self.scan_progress_var.set(0.)
        self.scan_state_var.set('RENDERING — 0.0%')
        self.scan_detail_var.set(description)
        self.status_var.set('Local rendering: 0% — ' + description)

    def _auto_error_text(self, exc):
        """Always retain a useful error message even if a program exits silently."""
        description=str(exc).strip() or f'{type(exc).__name__} (no error message)'
        if 'Error log:' not in description:
            saved=quality_engine._save_cazy_render_error(
                f'AutoDirector {type(exc).__name__}: {description}',
                traceback_text=traceback.format_exc())
            if saved:
                description+='\n\nError log: '+saved
        return description

    def open_last_render_error(self):
        """The log survives after a Windows error popup is dismissed."""
        path=quality_engine._cazy_render_error_log_path()
        if not path.is_file():
            messagebox.showinfo('AutoDirector error log',
                                'No local render error has been recorded yet.',
                                parent=self)
            return
        try:
            if os.name=='nt':
                os.startfile(str(path))
            else:
                subprocess.Popen(['xdg-open',str(path)])
        except OSError as exc:
            messagebox.showerror('AutoDirector error log',
                                 f'Could not open the log: {exc}\n{path}',
                                 parent=self)

    def _poll_auto_messages(self):
        try:
            while True:
                event, data = self._auto_messages.get_nowait()
                if event == 'progress':
                    fraction=max(0.,min(1.,float(data)))
                    self.scan_progress_var.set(fraction*100.)
                    if self._auto_busy:
                        self.scan_state_var.set(f'SCANNING: {fraction*100.:.1f}%')
                    self.status_var.set(f'Local fight scan: {fraction*100:.1f}%')
                elif event == 'scan_detail':
                    fraction=max(0.,min(1.,float(data.get('fraction',0.))))
                    elapsed=max(.001,time.monotonic()-(self._scan_started or time.monotonic()))
                    eta=elapsed*(1.-fraction)/fraction if fraction>.015 else None
                    remaining=(f'{int(eta//60)}m {int(eta%60):02d}s remaining'
                               if eta is not None else 'Calculating ETA…')
                    self.scan_progress_var.set(fraction*100.)
                    self.scan_state_var.set(f'SCANNING — {fraction*100.:.1f}%  |  {remaining}')
                    self.scan_detail_var.set(
                        f'Video {data["video_index"]}/{data["total_videos"]}: '
                        f'{data["filename"]}   •   '
                        f'{data["at"]:.1f}s / {data["duration"]:.1f}s   •   '
                        f'Events found: {data["found"]}')
                    self.status_var.set(self.scan_state_var.get())
                elif event == 'scan_done':
                    self._auto_busy = False
                    self.status_var.set(f'Found {len(data["candidates"])} possible result screens. Review suggested times.')
                    self.review_results(data)
                elif event == 'fullrun_done':
                    self._auto_busy = False
                    self.scan_progress_var.set(100.)
                    self.scan_state_var.set('SCAN COMPLETE — 100%')
                    counts=data.get('event_counts',{})
                    self.scan_detail_var.set(
                        f'Actual OCR events: Start {counts.get("start",0)}  •  '
                        f'Other Side {counts.get("switch",0)}  •  '
                        f'Completed {counts.get("complete",0)}  •  '
                        f'Failed {counts.get("failure",0)}')
                    self._full_run_result = data
                    try:
                        _autodirector_save_scan_cache(data,self._current_scan_paths())
                        saved=' Auto-saved; reopen with REVIEW SAVED CUTS.'
                    except (ValueError,OSError,TypeError) as exc:
                        saved=' Could not save scan: '+str(exc)
                    self.status_var.set(
                        f'Found {data["completed_chambers"]} completed chambers / '
                        f'{len(data["segments"])} halves.'+saved)
                    self.review_full_run(data)
                elif event == 'render_progress':
                    pct, step = data
                    pct = max(0., min(100., float(pct)))
                    self.scan_progress_var.set(max(pct, self.scan_progress_var.get()))
                    elapsed = max(0., time.monotonic() - (self._render_started or time.monotonic()))
                    clock = f'{int(elapsed // 60):02d}:{int(elapsed % 60):02d}'
                    self.scan_state_var.set(f'RENDERING — {pct:.1f}%  |  Elapsed {clock}')
                    self.scan_detail_var.set(f'Current stage: {step}')
                    self.status_var.set(f'Local rendering: {pct:.0f}% — {step}')
                elif event == 'render_done':
                    self._auto_busy = False
                    self.scan_progress_var.set(100.)
                    self.scan_state_var.set('RENDER COMPLETE — 100%')
                    self.scan_detail_var.set('Finished video: ' + data['video'])
                    self.status_var.set('Finished: ' + data['video'])
                    messagebox.showinfo('AutoDirector finished',
                        'Your local package is ready:\n\n' + '\n'.join(data.values()) +
                        '\n\nNothing was uploaded.', parent=self)
                elif event == 'error':
                    self._auto_busy = False
                    self.scan_state_var.set('SCAN / RENDER STOPPED')
                    self.scan_detail_var.set(str(data))
                    self.status_var.set('AutoDirector: ' + str(data))
                    messagebox.showerror('AutoDirector', str(data), parent=self)
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(150, self._poll_auto_messages)

    def review_results(self, result):
        if self._review_window is not None and self._review_window.winfo_exists():
            self._review_window.destroy()
        win = tk.Toplevel(self)
        self._review_window = win
        win.title('Cazy AutoDirector — Review Detected Cuts')
        win.geometry('880x590')
        win.minsize(660, 460)
        win.configure(bg=BG)
        win.transient(self.winfo_toplevel())
        body = tk.Frame(win, bg=BG)
        body.pack(fill='both', expand=True, padx=18, pady=15)
        self._label(body, 'REVIEW DETECTED RESULTS', 17, ACCENT2, True).pack(anchor='w')
        self._label(body, Path(result['path']).name, 10, TEXT, True).pack(anchor='w', pady=(6, 1))
        self._label(body, f'Duration {result["duration"]:.1f}s  •  OCR '
                    + ('available' if result['ocr_available'] else 'not installed')
                    + '  •  Results may include failed attempts: verify manually.',
                    9, YELLOW).pack(anchor='w', pady=(1, 10))
        table = ttk.Treeview(body, show='headings',
                             columns=('when','start','end','match','why'), height=8)
        for key,label,width in [('when','SCREEN AT',90),('start','START',80),
                                 ('end','END',80),('match','CONFIDENCE',100),
                                 ('why','DETECTION EVIDENCE',390)]:
            table.heading(key, text=label)
            table.column(key, width=width, anchor='w')
        table.pack(fill='both', expand=True)
        for n, item in enumerate(result['candidates']):
            table.insert('', tk.END, iid=str(n),
                         values=(item['at'],item['start'],item['end'],
                                 f'{item["confidence"]:.0%}',item['reason']))
        if not result['candidates']:
            self._label(body, 'No candidate found. Enter the desired cut times manually '
                              'or choose a success screenshot and scan again.',
                        9, YELLOW).pack(anchor='w', pady=5)
        fields = tk.Frame(body, bg=BG)
        fields.pack(fill='x', pady=(14, 8))
        start_var = tk.StringVar(value=str(max(0, result['duration'] - 180)))
        end_var = tk.StringVar(value=str(result['duration']))
        self._label(fields,'START (seconds)',9,TEXT,True).pack(side='left')
        tk.Entry(fields, width=12, textvariable=start_var, bg=CARD2, fg=TEXT,
                 insertbackground=TEXT).pack(side='left', padx=(8,18), ipady=6)
        self._label(fields,'END (seconds)',9,TEXT,True).pack(side='left')
        tk.Entry(fields, width=12, textvariable=end_var, bg=CARD2, fg=TEXT,
                 insertbackground=TEXT).pack(side='left', padx=8, ipady=6)

        def pick(_event=None):
            selection = table.selection()
            if selection:
                item = result['candidates'][int(selection[0])]
                start_var.set(str(item['start']))
                end_var.set(str(item['end']))
        table.bind('<<TreeviewSelect>>', pick)
        if result['candidates']:
            table.selection_set('0')
            pick()
        self._label(body, 'Select a candidate, correct START/END, then render. '
                          'Preset comes from your Quality Lab saved presets.',
                    9, MUTED).pack(anchor='w', pady=(4, 11))
        actions = tk.Frame(body, bg=BG)
        actions.pack(fill='x')
        self._button(actions, 'Preview Original', lambda: self._open_auto_source(result['path'])).pack(side='left')
        self._button(actions, 'RENDER THIS CUT LOCALLY',
                     lambda: self.render_reviewed(result,start_var.get(),end_var.get(),table),
                     True).pack(side='right')
        self._button(actions,'Close',win.destroy).pack(side='right',padx=8)

    def _open_auto_source(self, path):
        try:
            if os.name == 'nt':
                os.startfile(path)
            else:
                import sys
                subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open',path])
        except (OSError,AttributeError) as exc:
            messagebox.showerror('Preview error',str(exc),parent=self)

    def render_reviewed(self, result, begin, finish, table):
        if self._auto_busy:
            messagebox.showinfo('Busy','Another AutoDirector job is running.',parent=self)
            return
        try:
            start, end = float(begin),float(finish)
            if not (0 <= start < end <= result['duration']+.15):
                raise ValueError('Times must be between zero and the recording duration.')
        except ValueError as exc:
            messagebox.showerror('Invalid cut',str(exc),parent=self)
            return
        preset = self.preset_var.get()
        try:
            prefs = quality_engine.load_preferences()
            if preset and preset != 'Use last-used settings' and preset not in prefs['presets']:
                raise ValueError('Saved preset not found. Click Reload Saved Presets first.')
        except (ValueError,OSError) as exc:
            messagebox.showerror('Render preset error',str(exc),parent=self)
            return
        folder = filedialog.askdirectory(parent=self,title='Choose a local folder for finished video + thumbnail + title')
        if not folder:
            return
        if not self.save():
            return
        source = result['path']
        try:
            assigned = _autodirector_choose_export_music(self.state, source)
        except ValueError as exc:
            messagebox.showerror('AutoDirector music',str(exc),parent=self)
            return
        if not messagebox.askyesno('Confirm local render',
            f'Cut: {start:.1f}s → {end:.1f}s\n'
            f'Preset: {preset or "Use last-used settings"}\n'
            f'Music: {Path(assigned).name if assigned else "None"}\n'
            f'Destination: {folder}\n\n'
            'Render locally? Your original video is unchanged; nothing is uploaded.',
            parent=self):
            return
        if self.state.get('random_music') and assigned:
            self.state['recent_music']=assigned
            if not self.save():
                return
        selection = table.selection()
        matched_time = (result['candidates'][int(selection[0])]['at']
                        if selection else None)
        self._auto_busy = True
        self._auto_cancel.clear()
        self._begin_auto_render('Preparing reviewed segment with Quality Lab preset…')
        def background():
            try:
                output = quality_engine.cazy_render_local_package(
                    source, start, end, folder, preset,
                    music=assigned, success_at=matched_time,
                    cancel=self._auto_cancel,
                    progress=lambda pct,label: self._auto_messages.put(('render_progress',(pct,label))))
                self._auto_messages.put(('render_done',output))
            except Exception as exc:
                self._auto_messages.put(('error',self._auto_error_text(exc)))
        threading.Thread(target=background,daemon=True).start()
        if self._review_window is not None and self._review_window.winfo_exists():
            self._review_window.destroy()

    def cancel_full_run_job(self):
        if self._auto_busy:
            self._auto_cancel.set()
            self.scan_state_var.set('CANCELLING SCAN / RENDER…')
            self.scan_detail_var.set('Stopping the current operation.')
            self.status_var.set('Cancelling AutoDirector operation…')


    def manage_references(self):
        """Manage multiple screenshots independently for each Abyss event."""
        from tkinter import simpledialog
        refs=autodirector_fullrun.normalize_references(
            self.state.get('references',{}),self.state.get('success_reference',''))
        window=tk.Toplevel(self)
        window.title('Abyss Detection — Reference Screenshots')
        window.geometry('780x550')
        window.minsize(620,430)
        window.configure(bg=BG)
        body=tk.Frame(window,bg=BG)
        body.pack(fill='both',expand=True,padx=18,pady=16)
        self._label(body,'REFERENCE SCREENSHOT LIBRARY',15,ACCENT2,True).pack(anchor='w')
        self._label(body,'Add multiple examples of each game event. None are uploaded.',
                    9,MUTED).pack(anchor='w',pady=(4,10))
        kind_var=tk.StringVar(value='start')
        choices={v:k for k,v in autodirector_fullrun.REFERENCE_KINDS.items()}
        dropdown=ttk.Combobox(body,textvariable=kind_var,
                               values=list(choices),state='readonly',
                               style='Field.TCombobox')
        dropdown.pack(fill='x',pady=(0,8))
        kind_var.set(autodirector_fullrun.REFERENCE_KINDS['start'])
        listbox=tk.Listbox(body,bg=CARD2,fg=TEXT,selectbackground=ACCENT,
                           selectforeground=BG,relief='flat',font=('Segoe UI',10))
        listbox.pack(fill='both',expand=True)
        status=self._label(body,'',9,MUTED)
        status.pack(anchor='w',pady=7)
        def current_kind():
            return choices[kind_var.get()]
        def refresh():
            listbox.delete(0,tk.END)
            for item in refs[current_kind()]:
                listbox.insert(tk.END,Path(item).name)
            status.configure(text=f'{len(refs[current_kind()])} image(s) for {kind_var.get()}')
        dropdown.bind('<<ComboboxSelected>>',lambda event:refresh())
        def add():
            images=filedialog.askopenfilenames(
                parent=window,title='Add examples for '+kind_var.get(),
                filetypes=[('Screenshots','*.png *.jpg *.jpeg *.bmp'),
                           ('All files','*.*')])
            selected=refs[current_kind()]
            seen={os.path.normcase(os.path.abspath(x)) for x in selected}
            for name in images:
                full=str(Path(name).resolve())
                if os.path.normcase(os.path.abspath(full)) not in seen:
                    if len(selected)>=autodirector_fullrun.REFERENCE_LIMIT:
                        break
                    selected.append(full)
                    seen.add(os.path.normcase(os.path.abspath(full)))
            refresh()
        def remove():
            for index in reversed(listbox.curselection()):
                refs[current_kind()].pop(index)
            refresh()
        def commit():
            self.state['references']=refs
            # Legacy single-image path must not re-add removed screenshots.
            self.state['success_reference']=''
            if self.save():
                self.refresh()
                window.destroy()
        buttons=tk.Frame(body,bg=BG)
        buttons.pack(fill='x',pady=(8,0))
        self._button(buttons,'+ Add Screenshots',add,True).pack(side='left',padx=(0,7))
        self._button(buttons,'Remove Selected',remove).pack(side='left')
        self._button(buttons,'SAVE ALL REFERENCES',commit,True).pack(side='right')
        refresh()

    def ocr_install_help(self):
        import webbrowser
        messagebox.showinfo('Set up local text detection',
            'AutoDirector reads Genshin text with the free local Tesseract OCR engine.\n\n'
            '1. Install Tesseract for Windows with English language support.\n'
            '2. Return here and click Locate Tesseract OCR.\n'
            '3. Select tesseract.exe (often inside Program Files\\Tesseract-OCR).\n\n'
            'The game footage stays on your computer.',parent=self)
        webbrowser.open('https://github.com/UB-Mannheim/tesseract/wiki')

    def choose_ocr_engine(self):
        """Select locally installed tesseract.exe; no screenshots or cloud API."""
        path=filedialog.askopenfilename(
            parent=self,title='Select local Tesseract OCR executable',
            filetypes=[('Tesseract OCR','tesseract.exe'),('Programs','*.exe'),('All files','*.*')])
        if not path:
            return
        if not Path(path).is_file():
            messagebox.showerror('OCR setup','OCR executable was not found.',parent=self)
            return
        self.ocr_var.set(str(Path(path).resolve()))
        self.save()
        self.refresh()
        self.status_var.set('Local text recognition selected: '+self.ocr_var.get())

    def _current_scan_paths(self):
        return [job['path'] for job in self.state['queue']]

    def _show_saved_scan_status(self):
        """Show the reusable scan immediately on startup, without launching OCR."""
        if self.mode_var.get()!='Full Run' or not self.state['queue']:
            return
        try:
            result=_autodirector_load_scan_cache(self._current_scan_paths())
        except (FileNotFoundError,ValueError,OSError):
            return
        self._full_run_result=result
        self.scan_progress_var.set(100.)
        self.scan_state_var.set('SAVED SCAN READY — no OCR needed')
        self.scan_detail_var.set(
            f'{result.get("completed_chambers",0)} completed chambers • '
            f'{len(result["segments"])} saved half-clips. '
            'Click REVIEW SAVED CUTS to edit or render.')

    def reopen_saved_full_run(self):
        """Review existing timestamps after render failure or app restart."""
        if self._auto_busy:
            messagebox.showinfo('AutoDirector busy',
                                'Finish or cancel the current job before reviewing saved cuts.',
                                parent=self)
            return
        if self.mode_var.get()!='Full Run':
            messagebox.showinfo('Saved cuts','Switch the Editing Plan to Full Run.',
                                parent=self)
            return
        try:
            result=_autodirector_load_scan_cache(self._current_scan_paths())
        except (FileNotFoundError,ValueError,OSError) as exc:
            messagebox.showinfo('Saved Full Run',str(exc),parent=self)
            return
        self._full_run_result=result
        self.scan_state_var.set('SAVED SCAN READY — no OCR needed')
        self.scan_detail_var.set(
            f'{result.get("completed_chambers",0)} chambers, '
            f'{len(result["segments"])} saved half-clips. '
            'Review, adjust or render without scanning.')
        self.scan_progress_var.set(100.)
        self.review_full_run(result)


    def scan_entire_full_run(self):
        if self._auto_busy:
            messagebox.showinfo('AutoDirector busy','Another scan/render is running.',parent=self)
            return
        jobs=list(self.state['queue'])
        if not jobs:
            messagebox.showinfo('Full Run','Click + ADD VIDEOS first.',parent=self)
            return
        paths=[job['path'] for job in jobs]
        missing=[Path(p).name for p in paths if not Path(p).is_file()]
        if missing:
            messagebox.showerror('Missing videos','Re-add these recordings:\n' +
                                 '\n'.join(missing),parent=self)
            return
        if not self.save():
            return
        executable=quality_engine._cazy_tesseract(self.ocr_var.get())
        if not executable:
            self.status_var.set('Local text detection requires Tesseract OCR.')
            if messagebox.askyesno('Set up text detection',
                'AutoDirector now reads Start Challenge / On the other side / '
                'Challenge Completed with local OCR.\n\n'
                'It needs Tesseract OCR installed on your PC.\n'
                'Would you like to locate tesseract.exe?',parent=self):
                self.choose_ocr_engine()
            return
        self._auto_busy=True
        self._auto_cancel.clear()
        self._scan_started=time.monotonic()
        self._scan_last_fraction=0.
        self.scan_progress_var.set(0.)
        self.scan_state_var.set('SCANNING — 0.0%  |  Preparing video…')
        self.scan_detail_var.set(f'Starting OCR scan of {len(paths)} selected recording(s).')
        self.status_var.set(f'Scanning ALL {len(paths)} selected recording(s) in queue order…')
        def work():
            try:
                result=autodirector_fullrun.scan_full_run(
                    paths,{},ocr_path=executable,cancel=self._auto_cancel,
                    progress=lambda n:self._auto_messages.put(('progress',n)),
                    detail=lambda info:self._auto_messages.put(('scan_detail',info)))
                self._auto_messages.put(('fullrun_done',result))
            except Exception as exc:
                self._auto_messages.put(('error',self._auto_error_text(exc)))
        threading.Thread(target=work,daemon=True).start()

    def show_detection_report(self,result):
        """Explain zero clips using *actual detected events*, not saved images."""
        win=tk.Toplevel(self)
        win.title('AutoDirector — Detection Report')
        win.geometry('850x570')
        win.minsize(670,450)
        win.configure(bg=BG)
        body=tk.Frame(win,bg=BG)
        body.pack(fill='both',expand=True,padx=18,pady=14)
        self._label(body,'FULL RUN SCAN REPORT',17,ACCENT2,True).pack(anchor='w')
        self._label(body,f'{len(result.get("reports",[]))} recording(s) scanned  '
                         f'•  {result.get("completed_chambers",0)} completed chamber(s)',
                    10,TEXT,True).pack(anchor='w',pady=(8,7))
        counts=result.get('event_counts',{})
        if not counts:
            counts={k:sum(e.get('kind')==k for report in result.get('reports',[])
                          for e in report.get('events',[]))
                    for k in ('start','switch','complete','failure')}
        stats=('ACTUALLY DETECTED IN VIDEO:  '
               f'Start {counts.get("start",0)}  •  '
               f'Other Side {counts.get("switch",0)}  •  '
               f'Completed {counts.get("complete",0)}  •  '
               f'Failed {counts.get("failure",0)}')
        self._label(body,stats,10,ACCENT2,True).pack(anchor='w',pady=(0,8))
        hints=[]
        if not result.get('segments'):
            hints.append('No complete chamber sequence was found. Nothing will be rendered.')
        if not counts.get('switch',0):
            hints.append('No "On the other side..." transition was detected.')
        if not counts.get('start',0):
            hints.append('No "Start Challenge" prompt was detected.')
        if not counts.get('complete',0):
            hints.append('No "Challenge Completed" screen was detected.')
        for report in result.get('reports',[]):
            for note in report.get('notes',[]):
                hints.append(Path(report.get('path','video')).name+': '+note)
        if not hints:
            hints.append('Review the proposed half clips and their cut boundaries.')
        tk.Label(body,text='\n'.join(hints[:9]),bg=CARD2,fg=YELLOW,
                 font=('Segoe UI',9),justify='left',anchor='w',
                 wraplength=790,padx=12,pady=10).pack(fill='x',pady=(0,10))
        self._label(body,'Detected game events (video timestamps)',10,TEXT,True).pack(anchor='w')
        tree=ttk.Treeview(body,columns=('video','time','event','how'),show='headings')
        for col,label,width in [('video','RECORDING',230),('time','TIME (s)',86),
                                ('event','EVENT',135),('how','DETECTION METHOD',270)]:
            tree.heading(col,text=label)
            tree.column(col,width=width,anchor='w')
        tree.pack(fill='both',expand=True,pady=(6,10))
        for report in result.get('reports',[]):
            for event in report.get('events',[]):
                tree.insert('',tk.END,values=(
                    Path(report.get('path','')).name,event.get('at',''),
                    event.get('kind','').upper(),event.get('evidence','')))
        bottom=tk.Frame(body,bg=BG)
        bottom.pack(fill='x')
        self._button(bottom,'Locate OCR Program',
                     lambda:(win.destroy(),self.choose_ocr_engine())).pack(side='left')
        self._button(bottom,'Scan Again',
                     lambda:(win.destroy(),self.scan_entire_full_run())).pack(side='left',padx=7)
        self._button(bottom,'Close',win.destroy).pack(side='right')

    def review_full_run(self,result):
        if not result.get('segments'):
            self.show_detection_report(result)
            return
        if self._review_window is not None and self._review_window.winfo_exists():
            self._review_window.destroy()
        win=tk.Toplevel(self)
        self._review_window=win
        win.title('AutoDirector — Full Run: All Chambers, One Video')
        win.geometry('1150x700')
        win.minsize(850,530)
        win.configure(bg=BG)
        body=tk.Frame(win,bg=BG)
        body.pack(fill='both',expand=True,padx=18,pady=16)
        self._label(body,'FULL RUN  •  ONE FINISHED VIDEO',16,ACCENT2,True).pack(anchor='w')
        summary=f'{result["completed_chambers"]} completed chamber(s) | {len(result["segments"])} half-clips | {len(result["reports"])} recording(s)'
        self._label(body,summary,10,TEXT,True).pack(anchor='w',pady=(7,3))
        self._label(body,'Review the cut boundaries. Disable anything incorrect. '
                         'All enabled halves will be JOINED in order into ONE MP4.',
                    9,YELLOW).pack(anchor='w',pady=(0,10))
        table=ttk.Treeview(body,columns=('use','chamber','side','video','start','end','evidence'),
                           show='headings',selectmode='browse',height=13)
        for field,label,width in (
            ('use','USE',55),('chamber','CHAMBER',83),('side','SIDE',125),
            ('video','RECORDING',175),('start','START',85),('end','END',85),
            ('evidence','DETECTION',330)):
            table.heading(field,text=label)
            table.column(field,width=width,anchor='w')
        table.pack(fill='both',expand=True)
        segments=[dict(seg) for seg in result['segments']]
        # Preserve the exact reviewed source versions; do not write stale
        # timestamps as though they belonged to a replaced OBS recording.
        review_paths=[job['path'] for job in self.state['queue']]
        try:
            review_fingerprint=_autodirector_source_fingerprint(review_paths)
        except OSError:
            review_fingerprint=None
        def persist_review():
            result['segments']=[dict(seg) for seg in segments]
            self._full_run_result=result
            try:
                if (review_fingerprint is None or
                        _autodirector_source_fingerprint(review_paths)!=review_fingerprint):
                    raise ValueError('Original recording changed. Rescan before saving these cuts.')
                _autodirector_save_scan_cache(result,review_paths)
            except (OSError,ValueError,TypeError) as exc:
                self.status_var.set('Could not save reviewed cuts: '+str(exc))
                return False
            return True
        for i,seg in enumerate(segments):
            table.insert('',tk.END,iid=str(i),values=(
                'YES' if seg.get('enabled',True) else 'NO',
                seg['chamber'],seg['side'],Path(seg['path']).name,
                f'{seg["start"]:.2f}',f'{seg["end"]:.2f}',seg.get('evidence','manual')))
        fields=tk.Frame(body,bg=BG)
        fields.pack(fill='x',pady=(11,8))
        start=tk.StringVar()
        end=tk.StringVar()
        self._label(fields,'START (sec)',9,TEXT,True).pack(side='left')
        tk.Entry(fields,width=12,bg=CARD2,fg=TEXT,insertbackground=TEXT,
                 textvariable=start).pack(side='left',padx=(6,14),ipady=7)
        self._label(fields,'END (sec)',9,TEXT,True).pack(side='left')
        tk.Entry(fields,width=12,bg=CARD2,fg=TEXT,insertbackground=TEXT,
                 textvariable=end).pack(side='left',padx=(6,14),ipady=7)
        detail=tk.StringVar(value='Select a half to edit the start/end times')
        tk.Label(body,textvariable=detail,fg=MUTED,bg=BG,anchor='w',
                 font=('Segoe UI',9)).pack(fill='x',pady=(0,9))
        def selected_index():
            rows=table.selection()
            return int(rows[0]) if rows else None
        def choose(_event=None):
            i=selected_index()
            if i is None:return
            item=segments[i]
            start.set(str(item['start']))
            end.set(str(item['end']))
            detail.set(f'Chamber {item["chamber"]} {item["side"]}  •  {item["path"]}')
        table.bind('<<TreeviewSelect>>',choose)
        def update_row(i):
            seg=segments[i]
            table.item(str(i),values=(
                'YES' if seg.get('enabled',True) else 'NO',seg['chamber'],
                seg['side'],Path(seg['path']).name,
                f'{seg["start"]:.2f}',f'{seg["end"]:.2f}',
                seg.get('evidence','manual')))
        def apply_times():
            i=selected_index()
            if i is None:return False
            try:
                a,b=float(start.get()),float(end.get())
                if not (0<=a<b):raise ValueError('Start must be before end')
                segments[i]['start']=a
                segments[i]['end']=b
                update_row(i)
                return persist_review()
            except ValueError as exc:
                messagebox.showerror('Invalid cut',str(exc),parent=win)
                return False
        def toggle():
            i=selected_index()
            if i is None:return
            segments[i]['enabled']=not segments[i].get('enabled',True)
            update_row(i)
            persist_review()
        def preview():
            i=selected_index()
            if i is not None:self._open_auto_source(segments[i]['path'])
        def add_manual():
            if len(segments)>=autodirector_fullrun.SEGMENT_MAX:
                messagebox.showerror('Full Run','Too many segments',parent=win)
                return
            dialog=tk.Toplevel(win)
            dialog.configure(bg=BG)
            dialog.title('Add Half Manually')
            dialog.geometry('520x290')
            panel=tk.Frame(dialog,bg=BG)
            panel.pack(fill='both',expand=True,padx=14,pady=14)
            files=[job['path'] for job in self.state['queue'] if Path(job['path']).is_file()]
            names=[Path(x).name for x in files]
            selection=tk.StringVar(value=names[0] if names else '')
            self._label(panel,'Recording',9,TEXT,True).pack(anchor='w')
            cb=ttk.Combobox(panel,state='readonly',values=names,textvariable=selection)
            cb.pack(fill='x',pady=5)
            a=tk.StringVar(value='0')
            b=tk.StringVar(value='10')
            side=tk.StringVar(value='First Half')
            self._label(panel,'Side',9,TEXT,True).pack(anchor='w')
            ttk.Combobox(panel,state='readonly',values=['First Half','Second Half'],
                         textvariable=side).pack(fill='x',pady=5)
            row=tk.Frame(panel,bg=BG)
            row.pack(fill='x',pady=8)
            tk.Entry(row,textvariable=a,width=10).pack(side='left')
            tk.Entry(row,textvariable=b,width=10).pack(side='left',padx=7)
            def commit_manual():
                try:
                    index=names.index(selection.get())
                    x,y=float(a.get()),float(b.get())
                    if not(0<=x<y):raise ValueError('Bad timestamps')
                    seg={'path':files[index],'chamber':result['completed_chambers']+1,
                         'side':side.get(),'start':x,'end':y,'enabled':True,
                         'evidence':'Manual (reviewed)'}
                    segments.append(seg)
                    i=len(segments)-1
                    table.insert('',tk.END,iid=str(i))
                    update_row(i)
                    table.selection_set(str(i))
                    choose()
                    persist_review()
                    dialog.destroy()
                except (ValueError,IndexError) as exc:
                    messagebox.showerror('Manual half',str(exc),parent=dialog)
            self._button(panel,'ADD HALF',commit_manual,True).pack(anchor='e',pady=5)
        def export():
            i=selected_index()
            if i is not None and start.get() and end.get():
                if not apply_times():
                    return
            if not persist_review():
                messagebox.showerror('Saved cuts','Could not save the reviewed cuts. Check the status and recording paths.',parent=win)
                return
            try:
                accepted=autodirector_fullrun.validate_full_run_segments(segments)
                prefs=quality_engine.load_preferences()
                preset=self.preset_var.get()
                if preset and preset!='Use last-used settings' and preset not in prefs['presets']:
                    raise ValueError('Saved preset not found. Reload saved presets.')
            except (ValueError,OSError) as exc:
                messagebox.showerror('Full Run',str(exc),parent=win)
                return
            if not self.save():
                return
            try:
                music=_autodirector_choose_export_music(self.state)
            except ValueError as exc:
                messagebox.showerror('AutoDirector music',str(exc),parent=win)
                return
            folder=filedialog.askdirectory(parent=win,title='Where should the ONE finished Full Run video go?')
            if not folder:return
            if not messagebox.askyesno('Export ONE Full Run',
                f'Join {len(accepted)} halves from {len(set(x["path"] for x in accepted))} recordings.\n'
                f'Preset: {preset or "Use last-used settings"}\n'
                f'Music: {Path(music).name if music else "None"}\n'
                f'ONE finished MP4 + thumbnail + title.\n\n'
                'Render now? Your original files will remain untouched.',
                parent=win):
                return
            if self.state.get('random_music') and music:
                self.state['recent_music']=music
                if not self.save():
                    return
            self._auto_busy=True
            self._auto_cancel.clear()
            self._begin_auto_render(
                f'Preparing {len(accepted)} reviewed halves with preset: '
                f'{preset or "Use last-used settings"}')
            def work():
                try:
                    output=autodirector_fullrun.render_full_run(
                        accepted,folder,preset,music=music,cancel=self._auto_cancel,
                        progress=lambda pct,label:
                        self._auto_messages.put(('render_progress',(pct,label))))
                    self._auto_messages.put(('render_done',output))
                except Exception as exc:
                    self._auto_messages.put(('error',self._auto_error_text(exc)))
            threading.Thread(target=work,daemon=True).start()
            win.destroy()
        buttons=tk.Frame(body,bg=BG)
        buttons.pack(fill='x',pady=8)
        self._button(buttons,'Apply Times',apply_times).pack(side='left',padx=(0,6))
        self._button(buttons,'Enable / Disable',toggle).pack(side='left',padx=(0,6))
        self._button(buttons,'Preview Source',preview).pack(side='left',padx=(0,6))
        self._button(buttons,'+ Manual Half',add_manual).pack(side='left')
        self._button(buttons,'Scan Report',lambda:self.show_detection_report(result)).pack(
            side='left',padx=6)
        self._button(buttons,'RENDER ONE FULL RUN',export,True).pack(side='right')
        if segments:
            table.selection_set('0')
            choose()








class CreativeLabWindow(tk.Toplevel):
    """Unified Cazy Studio feature testbench, independent of clean Full Run."""

    def __init__(self,owner):
        super().__init__(owner)
        self.owner=owner
        self.title('Cazy Studio Creative Lab — All-in-One Test Build')
        self.geometry('1150x840')
        self.minsize(860,660)
        self.configure(bg=BG)
        self.transient(owner.winfo_toplevel())
        index=owner._selected()
        initial=(owner.state['queue'][index]['path'] if 0<=index<len(
            owner.state['queue']) else owner.state['queue'][0]['path']
            if owner.state['queue'] else '')
        try:
            music=_autodirector_choose_export_music(owner.state)
        except (ValueError,OSError):
            music=''
        self.source_var=tk.StringVar(value=initial)
        self.music_var=tk.StringVar(value=music)
        self.destination_var=tk.StringVar(
            value=str(Path.home()/'Videos'/'CazyStudioExports'))
        self.status_var=tk.StringVar(value=
            'All creative features are optional. Select a video, analyze highlights, then test a tool.')
        self.progress_var=tk.DoubleVar(value=0.)
        self._events=queue.Queue()
        self._cancel=threading.Event()
        self._busy=False
        self._highlights=[]
        self._result=None
        self._beats=[]
        self.shorts_seconds=tk.StringVar(value='45')
        self.cinematic_seconds=tk.StringVar(value='45')
        self.cinematic_strength=tk.StringVar(value='Medium')
        self.music_sync_var=tk.BooleanVar(value=True)
        self.thumb_title=tk.StringVar(value='THE ULTIMATE ABYSS RUN')
        self.thumb_subtitle=tk.StringVar(value='GENSHIN IMPACT • CAZY STUDIO')
        self.vsr_model=tk.StringVar(value='RealBasicVSR')
        self.vsr_repo=tk.StringVar(value='')
        self.vsr_weights=tk.StringVar(value='')
        self.vsr_python=tk.StringVar(value='')
        self.vsr_status=tk.StringVar(value='Model runtimes are external and not bundled.')
        self._build()
        self.after(150,self._poll)

    def _label(self,parent,text,size=10,color=TEXT,bold=False):
        return tk.Label(parent,text=text,bg=parent.cget('bg'),fg=color,
            font=('Segoe UI',size,'bold' if bold else 'normal'),anchor='w',
            justify='left')

    def _button(self,parent,title,callback,primary=False):
        return tk.Button(parent,text=title,command=callback,
            bg=ACCENT if primary else CARD2,fg='#101019' if primary else TEXT,
            relief='flat',font=('Segoe UI',9,'bold'),padx=12,pady=9)

    def _entry(self,parent,var):
        return tk.Entry(parent,textvariable=var,bg=CARD2,fg=TEXT,
            insertbackground=TEXT,relief='flat',font=('Segoe UI',10))

    def _build(self):
        header=tk.Frame(self,bg=BG)
        header.pack(fill='x',padx=16,pady=(12,4))
        self._label(header,'✦ CREATIVE LAB • ONE TEST BUILD',17,ACCENT,True).pack(
            side='left')
        self._label(header,'Full Run / OCR remain unchanged',9,GREEN).pack(
            side='right')
        inputs=tk.Frame(self,bg=CARD,padx=12,pady=8)
        inputs.pack(fill='x',padx=16,pady=(4,6))
        for name,var,callback in (
            ('VIDEO SOURCE',self.source_var,self.choose_source),
            ('MUSIC TRACK (optional)',self.music_var,self.choose_music),
            ('OUTPUT / BUG NOTES',self.destination_var,self.choose_destination)):
            line=tk.Frame(inputs,bg=CARD)
            line.pack(fill='x',pady=3)
            self._label(line,name,9,ACCENT2,True).pack(side='left',padx=(0,8))
            entry=self._entry(line,var)
            entry.configure(state='readonly',readonlybackground=CARD2)
            entry.pack(side='left',fill='x',expand=True,ipady=5)
            self._button(line,'Browse',callback).pack(side='left',padx=(6,0))
        # Reserve the pinned progress / cancel footer BEFORE the expanding tabs,
        # otherwise smaller Windows displays can clip the only Cancel control.
        footer=tk.Frame(self,bg=BG)
        footer.pack(side='bottom',fill='x',padx=16,pady=(0,12))
        self.tabs=ttk.Notebook(self)
        self.tabs.pack(fill='both',expand=True,padx=16,pady=(4,7))
        self.pages={}
        for title in ('Highlights','Shorts','Cinematic','Thumbnail',
                      'Music Sync','RealBasicVSR + EGVSR','Bug Notes'):
            page=tk.Frame(self.tabs,bg=BG,padx=14,pady=12)
            self.tabs.add(page,text=title)
            self.pages[title]=page
        self._make_highlights()
        self._make_shorts()
        self._make_cinematic()
        self._make_thumbnail()
        self._make_music_sync()
        self._make_vsr()
        self._make_bugs()
        self.progress=ttk.Progressbar(footer,orient='horizontal',
            variable=self.progress_var,maximum=100,mode='determinate')
        self.progress.pack(fill='x',ipady=3,pady=(0,5))
        bottom=tk.Frame(footer,bg=BG)
        bottom.pack(fill='x')
        tk.Label(bottom,textvariable=self.status_var,bg=BG,fg=ACCENT2,
            wraplength=930,justify='left',anchor='w',font=('Segoe UI',9)).pack(
            side='left',fill='x',expand=True)
        self.cancel_button=self._button(bottom,'CANCEL JOB',self.cancel)
        self.cancel_button.configure(state='disabled')
        self.cancel_button.pack(side='right',padx=(10,0))

    def _make_highlights(self):
        page=self.pages['Highlights']
        self._label(page,'01 • VISUAL HIGHLIGHT INTELLIGENCE — BETA',14,ACCENT,True).pack(
            anchor='w',pady=(0,3))
        self._label(page,'Uses actual motion/detail activity. It cannot yet identify named game attacks or damage values.',
                    9,YELLOW).pack(anchor='w',pady=(0,9))
        row=tk.Frame(page,bg=BG)
        row.pack(fill='x',pady=(0,8))
        self.analyze_button=self._button(row,'ANALYZE VISUAL HIGHLIGHTS',self.analyze,True)
        self.analyze_button.pack(side='left')
        self._button(row,'Select All',self.select_all).pack(side='left',padx=8)
        self._button(row,'Use Highlight Finder Results',self.reuse_highlights).pack(
            side='left')
        self._label(page,'Selected moments power Shorts, Cinematic and Thumbnail tabs.',
                    9,MUTED).pack(anchor='w',pady=(0,7))
        shell=tk.Frame(page,bg=BG)
        shell.pack(fill='both',expand=True)
        self.table=ttk.Treeview(shell,columns=('time','start','end','score'),
            show='headings',selectmode='extended')
        for col,label in (('time','PEAK TIME'),('start','CLIP START'),
                          ('end','CLIP END'),('score','ACTIVITY SCORE')):
            self.table.heading(col,text=label)
            self.table.column(col,width=110,stretch=True)
        self.table.pack(fill='both',expand=True,side='left')
        ttk.Scrollbar(shell,command=self.table.yview).pack(side='right',fill='y')
        self.table.bind('<<TreeviewSelect>>',lambda event:self._set_selected_status())

    def _make_shorts(self):
        page=self.pages['Shorts']
        self._label(page,'02 • SHORTS GENERATOR',15,ACCENT,True).pack(anchor='w')
        self._label(page,'One vertical 9:16 MP4 from the strongest selected highlights. '
            'Keeps full gameplay visible over a blurred background.',
            10,TEXT).pack(anchor='w',pady=(12,18))
        line=tk.Frame(page,bg=BG)
        line.pack(fill='x',pady=8)
        self._label(line,'Target duration:',10,ACCENT2,True).pack(side='left')
        ttk.Combobox(line,textvariable=self.shorts_seconds,
            values=('30','45','60','90'),state='readonly',width=9).pack(
            side='left',padx=9)
        self._label(line,'seconds',9,MUTED).pack(side='left')
        tk.Checkbutton(page,text='Sync soundtrack energy peak with montage opening',
            variable=self.music_sync_var,bg=BG,fg=TEXT,
            selectcolor=CARD2,activebackground=BG).pack(anchor='w',pady=10)
        self._button(page,'EXPORT VERTICAL SHORT (MP4)',self.export_short,True).pack(
            fill='x',pady=(20,10))
        self._label(page,'One clip montage + JSON cut manifest. Your Full Run remains untouched.',
            9,MUTED).pack(anchor='w')

    def _make_cinematic(self):
        page=self.pages['Cinematic']
        self._label(page,'03 • CINEMATIC DIRECTOR — EFFECTS BETA',
            15,ACCENT,True).pack(anchor='w')
        self._label(page,'Optional standalone montage with slow-motion emphasis, zoom, '
            'subtle impact shake and stronger contrast.',
            10,TEXT).pack(anchor='w',pady=(14,15))
        row=tk.Frame(page,bg=BG)
        row.pack(fill='x',pady=7)
        self._label(row,'Montage duration:',10,ACCENT2,True).pack(side='left')
        ttk.Combobox(row,textvariable=self.cinematic_seconds,
            values=('30','45','60','90'),state='readonly',width=9).pack(side='left',padx=10)
        self._label(row,'Effect strength:',10,ACCENT2,True).pack(side='left',padx=(20,0))
        ttk.Combobox(row,textvariable=self.cinematic_strength,
            values=('Low','Medium','High'),state='readonly',width=12).pack(side='left',padx=10)
        self._button(page,'EXPORT CINEMATIC MONTAGE (MP4)',
            self.export_cinematic,True).pack(fill='x',pady=(22,10))
        self._label(page,'This beta uses FFmpeg effects rather than generative AI. '
            'Speed ramps and learned dodge/burst classification are later steps.',
            9,YELLOW).pack(anchor='w')

    def _make_thumbnail(self):
        page=self.pages['Thumbnail']
        self._label(page,'04 • THUMBNAIL STUDIO',15,ACCENT,True).pack(anchor='w')
        self._label(page,'Extract a dramatic frame at a selected highlight and create '
            'a separate 1280×720 PNG with editable text.',
            10,TEXT).pack(anchor='w',pady=(14,14))
        for label,var in (('MAIN TITLE',self.thumb_title),
                          ('SUBTITLE',self.thumb_subtitle)):
            self._label(page,label,9,ACCENT2,True).pack(anchor='w',pady=(7,3))
            self._entry(page,var).pack(fill='x',ipady=10)
        self._button(page,'EXPORT THUMBNAIL (PNG)',
            self.export_thumbnail,True).pack(fill='x',pady=(25,6))
        self._label(page,'Uses the selected highlight time, or 5 seconds if no highlights are selected.',
            9,MUTED).pack(anchor='w')

    def _make_music_sync(self):
        page=self.pages['Music Sync']
        self._label(page,'05 • MUSIC ENERGY / BEAT SYNCHRONIZATION',
            15,ACCENT,True).pack(anchor='w')
        self._label(page,'Analyze the selected MP3 and make a new, beat-aligned video copy. '
            'Current Full Run audio is never overwritten.',
            10,TEXT).pack(anchor='w',pady=(14,12))
        self._button(page,'ANALYZE MUSIC PEAKS',self.analyze_beats).pack(
            anchor='w',pady=(0,8))
        self.beats_label=self._label(page,'No music analyzed yet',10,MUTED)
        self.beats_label.pack(anchor='w',pady=(2,15))
        self._button(page,'EXPORT BEAT-ALIGNED COPY (MP4)',
            self.export_music_sync,True).pack(fill='x',pady=(12,10))
        self._label(page,'Energy peaks are estimated from audio loudness; precise musical beat '
            'transcription and cut-to-beat are still future upgrades.',
            9,YELLOW).pack(anchor='w')

    def _make_vsr(self):
        page=self.pages['RealBasicVSR + EGVSR']
        self._label(page,'06 • NEURAL VIDEO RESTORATION / A-B LAB',
            14,ACCENT,True).pack(anchor='w')
        self._label(page,'Real neural inference only: official RealBasicVSR script or '
            'a configured EGVSR video adapter. No Lanczos masquerading as AI.',
            9,YELLOW).pack(anchor='w',pady=(9,14))
        model_row=tk.Frame(page,bg=BG)
        model_row.pack(fill='x',pady=4)
        self._label(model_row,'Select model:',10,ACCENT2,True).pack(side='left')
        ttk.Combobox(model_row,textvariable=self.vsr_model,
            values=('RealBasicVSR','EGVSR'),state='readonly',width=20).pack(
            side='left',padx=12)
        for title,var,action in (
            ('MODEL REPOSITORY FOLDER',self.vsr_repo,self.choose_vsr_repo),
            ('MODEL WEIGHTS (.pth)',self.vsr_weights,self.choose_vsr_weights),
            ('MODEL PYTHON / CUDA ENVIRONMENT',self.vsr_python,self.choose_vsr_python)):
            line=tk.Frame(page,bg=BG)
            line.pack(fill='x',pady=4)
            self._label(line,title,9,ACCENT2).pack(anchor='w')
            controls=tk.Frame(line,bg=BG)
            controls.pack(fill='x')
            self._entry(controls,var).pack(side='left',fill='x',expand=True,ipady=6)
            self._button(controls,'Browse',action).pack(side='right',padx=(7,0))
        tk.Label(page,textvariable=self.vsr_status,bg=BG,fg=YELLOW,
            font=('Segoe UI',9),wraplength=960,justify='left',anchor='w').pack(
            fill='x',pady=(12,8))
        row=tk.Frame(page,bg=BG)
        row.pack(fill='x',pady=(8,5))
        self._button(row,'CHECK MODEL SETUP',self.check_vsr).pack(side='left')
        self._button(row,'RENDER REAL MODEL A/B • FIRST 8 SECONDS',
            self.preview_vsr,True).pack(side='right')
        self._label(page,'EGVSR requires a compatible cazy_egvsr_video.py wrapper '
            'in its model folder; the original research code does not take video files directly.',
            9,MUTED).pack(anchor='w',pady=(15,0))

    def _make_bugs(self):
        page=self.pages['Bug Notes']
        self._label(page,'07 • TEST EVERYTHING / WRITE BUG NOTES',
            15,ACCENT,True).pack(anchor='w')
        self._label(page,'Edit this checklist freely, then save one Markdown report.',
            9,TEXT).pack(anchor='w',pady=(6,10))
        self.bug_editor=tk.Text(page,bg=CARD2,fg=TEXT,insertbackground=TEXT,
            relief='flat',wrap='word',font=('Consolas',10),undo=True)
        self.bug_editor.pack(fill='both',expand=True)
        self.bug_editor.insert('1.0',"""# Cazy Studio — All-in-One Creative Lab Test Notes

## Your PC / version
- Installed Studio version:
- Test recording:
- Date:

## [ ] Existing Full Run + random MP3 music
- Result:
- Bug / steps to reproduce:

## [ ] Music Hunter search + batch conversion
- Result:
- Bug / steps to reproduce:

## [ ] Highlight Finder
- Do candidate moments match the real fights?
- Result / bug:

## [ ] Shorts Generator (9:16)
- Export success? Video/audio? Cropping?
- Bug / steps:

## [ ] Cinematic Director
- Slow motion, zoom, camera movement smooth?
- Bug / steps:

## [ ] Thumbnail Studio
- Frame choice / text / output:
- Bug / steps:

## [ ] Music Sync
- Correct soundtrack? Beat timing? Original audio?
- Bug / steps:

## [ ] RealBasicVSR + EGVSR readiness / A-B
- Models installed? CUDA? Inference speed? Visual quality?
- Bug / steps:

## Other issues / expected vs actual

""")
        self.bug_editor.insert('end',f'\nStudio version: {APP_VERSION}\n')
        self._button(page,'SAVE ALL BUG NOTES (.MD)',
            self.save_bug_notes,True).pack(fill='x',pady=(10,0))

    def choose_source(self):
        filename=filedialog.askopenfilename(parent=self,title='Choose gameplay or Full Run',
                filetypes=[('Video recordings','*.mp4 *.mkv *.mov *.avi *.webm'),
                           ('All files','*.*')])
        if filename:
            self.source_var.set(filename)
            self._highlights=[]
            self._result=None
            self.table.delete(*self.table.get_children())
            self.status_var.set('New video selected. Analyze its highlights first.')

    def choose_music(self):
        filename=filedialog.askopenfilename(parent=self,title='Select soundtrack',
                filetypes=[('Audio','*.mp3 *.wav *.m4a *.flac *.ogg'),
                           ('All files','*.*')])
        if filename:self.music_var.set(filename)

    def choose_destination(self):
        folder=filedialog.askdirectory(parent=self,title='Choose creative exports and bug notes folder')
        if folder:self.destination_var.set(folder)

    def choose_vsr_repo(self):
        folder=filedialog.askdirectory(parent=self,title='Locate installed model repository')
        if folder:self.vsr_repo.set(folder)

    def choose_vsr_weights(self):
        filename=filedialog.askopenfilename(parent=self,title='Choose pretrained .pth checkpoint',
                filetypes=[('PyTorch checkpoints','*.pth *.pt'),('All files','*.*')])
        if filename:self.vsr_weights.set(filename)

    def choose_vsr_python(self):
        filename=filedialog.askopenfilename(parent=self,title='Choose model CUDA Python executable',
            filetypes=[('Python executable','python.exe python3.exe'),('All files','*.*')])
        if filename:self.vsr_python.set(filename)

    def _busy_state(self,flag):
        self._busy=bool(flag)
        self.cancel_button.configure(state='normal' if flag else 'disabled')
        self.analyze_button.configure(state='disabled' if flag else 'normal')

    def _work(self,kind,action):
        if self._busy:return
        self._busy_state(True)
        self.progress_var.set(0.)
        def run():
            try:
                result=action()
                self._events.put((kind,result))
            except Exception as exc:
                self._events.put(('error',str(exc)))
        threading.Thread(target=run,daemon=True).start()

    def _progress(self,pct,msg):
        self._events.put(('progress',(pct,msg)))

    def _selected_highlights(self):
        selection=self.table.selection()
        return [self._highlights[int(i)] for i in sorted(selection,key=int)
                if 0<=int(i)<len(self._highlights)]

    def _highlight_anchor(self):
        selected=self._selected_highlights()
        return float(selected[0]['at']) if selected else 0.

    def _set_selected_status(self):
        if not self._busy and self._highlights:
            self.status_var.set(f'{len(self._selected_highlights())} of '
                f'{len(self._highlights)} visual highlights selected. '
                'Shorts and Cinematic tools will use this selection.')

    def select_all(self):
        rows=self.table.get_children()
        if rows:self.table.selection_set(*rows)
        self._set_selected_status()

    def reuse_highlights(self):
        other=getattr(self.owner,'_highlight_finder_window',None)
        report=getattr(other,'_report',None)
        if (not isinstance(report,dict) or
                report.get('source')!=self.source_var.get()):
            messagebox.showinfo('Creative Lab',
                'Open Highlight Finder and analyze this same video first, or click '
                'ANALYZE VISUAL HIGHLIGHTS here.',parent=self)
            return
        self._show_highlights(report)

    def _show_highlights(self,report):
        self._result=report
        self._highlights=list(report.get('highlights') or [])
        self.table.delete(*self.table.get_children())
        for i,item in enumerate(self._highlights):
            self.table.insert('',tk.END,iid=str(i),values=(
                f'{item["at"]:.2f}s',f'{item["start"]:.2f}s',
                f'{item["end"]:.2f}s',f'{item["score"]:.1f}'))
        self.select_all()
        self.status_var.set(f'{len(self._highlights)} visual candidates ready. '
                            'Choose Shorts, Cinematic or Thumbnail to export.')

    def analyze(self):
        filename=self.source_var.get().strip()
        if not Path(filename).is_file():
            messagebox.showerror('Creative Lab','Choose an existing video file.',parent=self)
            return
        self._cancel.clear()
        self._work('highlights',lambda:quality_engine.highlight_finder_scan(
            filename,limit=20,clip_seconds=8.,cancel=self._cancel,
            progress=self._progress))

    def _check_source(self,need_highlights=False):
        if not Path(self.source_var.get()).is_file():
            messagebox.showerror('Creative Lab','Select an existing video first.',parent=self)
            return False
        if need_highlights and not self._selected_highlights():
            messagebox.showinfo('Creative Lab',
                'Analyze visual highlights in the Highlights tab first.',parent=self)
            self.tabs.select(self.pages['Highlights'])
            return False
        return True

    def _render_montage(self,mode):
        if not self._check_source(True):return
        length=self.shorts_seconds.get() if mode=='shorts' else self.cinematic_seconds.get()
        try:seconds=float(length)
        except ValueError:
            messagebox.showerror('Creative Lab','Choose a valid montage length.',parent=self)
            return
        self._cancel.clear()
        music=self.music_var.get()
        self.status_var.set('Exporting separate '+mode+' video; Full Run will not change.')
        self._work(mode,lambda:quality_engine.creative_export_montage(
            self.source_var.get(),self._selected_highlights(),self.destination_var.get(),
            mode=mode,target_seconds=seconds,music=music,
            beat_sync=self.music_sync_var.get(),
            strength=self.cinematic_strength.get(),progress=self._progress,
            cancel=self._cancel))

    def export_short(self):
        self._render_montage('shorts')

    def export_cinematic(self):
        self._render_montage('cinematic')

    def export_thumbnail(self):
        if not self._check_source():return
        anchor=self._highlight_anchor() or 5.
        self._work('thumbnail',lambda:quality_engine.creative_export_thumbnail(
            self.source_var.get(),anchor,self.destination_var.get(),
            self.thumb_title.get(),self.thumb_subtitle.get()))

    def analyze_beats(self):
        music=self.music_var.get()
        if not Path(music).is_file():
            messagebox.showinfo('Music Sync','Choose a music track first.',parent=self)
            return
        self._work('beats',lambda:quality_engine._creative_audio_peaks(
            music,progress=self._progress))

    def export_music_sync(self):
        if not self._check_source():return
        if not Path(self.music_var.get()).is_file():
            messagebox.showinfo('Music Sync','Choose a music track first.',parent=self)
            return
        self._cancel.clear()
        self._work('sync',lambda:quality_engine.creative_music_sync_copy(
            self.source_var.get(),self.music_var.get(),
            self.destination_var.get(),anchor=self._highlight_anchor(),
            progress=self._progress,cancel=self._cancel))

    def check_vsr(self):
        result=quality_engine.creative_vsr_preflight(
            self.vsr_model.get(),self.vsr_repo.get(),self.vsr_weights.get(),
            self.vsr_python.get())
        self.vsr_status.set(result['message'])
        self.status_var.set(result['status'])
        return result

    def preview_vsr(self):
        if not self._check_source():return
        readiness=self.check_vsr()
        if not readiness['ready']:
            messagebox.showinfo('VSR Model Setup',readiness['message'],parent=self)
            return
        self._cancel.clear()
        self._work('vsr',lambda:quality_engine.creative_vsr_ab_preview(
            self.source_var.get(),self.destination_var.get(),
            self.vsr_model.get(),self.vsr_repo.get(),self.vsr_weights.get(),
            self.vsr_python.get(),seconds=8,
            progress=self._progress,cancel=self._cancel))

    def save_bug_notes(self):
        report=self.bug_editor.get('1.0','end-1c').strip()
        if not report:
            messagebox.showinfo('Bug Notes','Write a bug or test note first.',parent=self)
            return
        try:
            target=quality_engine.creative_bug_report_path(self.destination_var.get(),
                title='Cazy_Studio_Creative_Test_Report')
            target.write_text(report+'\n',encoding='utf-8')
        except (OSError,ValueError) as exc:
            messagebox.showerror('Bug Notes',str(exc),parent=self)
            return
        self.status_var.set('Bug notes saved: '+str(target))
        messagebox.showinfo('Bug Notes','Saved your notes to:\n'+str(target),parent=self)

    def cancel(self):
        self._cancel.set()
        self.status_var.set('Cancellation requested. Current media stage is stopping.')

    def _poll(self):
        if not self.winfo_exists():return
        try:
            while True:
                kind,data=self._events.get_nowait()
                if kind=='progress':
                    pct,msg=data
                    self.progress_var.set(max(0.,min(100.,float(pct)*100)))
                    self.status_var.set(str(msg))
                    continue
                self._busy_state(False)
                if kind=='highlights':
                    self._show_highlights(data)
                elif kind=='beats':
                    self._beats=list(data)
                    offset=quality_engine.creative_music_offset(
                        self._beats,self._highlight_anchor())
                    self.beats_label.configure(text=
                        f'{len(self._beats)} musical peaks detected. '
                        f'Estimated soundtrack offset: {offset:.2f}s')
                    self.status_var.set('Music energy analysis completed.')
                elif kind in ('shorts','cinematic','sync'):
                    self.progress_var.set(100)
                    output=data['video']
                    self.status_var.set('Created: '+str(output))
                    messagebox.showinfo('Creative Lab','Export complete:\n'+str(output),parent=self)
                elif kind=='thumbnail':
                    self.status_var.set('Thumbnail saved: '+data['image'])
                    messagebox.showinfo('Creative Lab','Thumbnail saved:\n'+data['image'],parent=self)
                elif kind=='vsr':
                    self.progress_var.set(100)
                    self.vsr_status.set('Model inference completed; comparison video: '+data['comparison'])
                    self.status_var.set(self.vsr_status.get())
                    messagebox.showinfo('VSR A/B','Open this comparison video:\n'+
                        data['comparison'],parent=self)
                elif kind=='error':
                    self.status_var.set('Creative Lab error: '+str(data)[:750])
                    messagebox.showerror('Creative Lab',str(data)[-1600:],parent=self)
        except queue.Empty:
            pass
        self.after(150,self._poll)


class HighlightFinderWindow(tk.Toplevel):
    """Separate optional visual highlight suggestions; no Abyss cut changes."""

    def __init__(self,owner):
        super().__init__(owner)
        self.owner=owner
        self.title('Cazy Highlight Finder — Visual Activity Beta')
        self.geometry('1040x760')
        self.minsize(760,600)
        self.configure(bg=BG)
        self.transient(owner.winfo_toplevel())
        chosen=owner._selected()
        source=(owner.state['queue'][chosen]['path']
                if 0<=chosen<len(owner.state['queue']) else
                (owner.state['queue'][0]['path'] if owner.state['queue'] else ''))
        self.source_var=tk.StringVar(value=source)
        self.length_var=tk.StringVar(value='8')
        self.max_var=tk.StringVar(value='10')
        self.status_var=tk.StringVar(value='Choose a recording, scan visual motion, review, then export clips.')
        self.progress_var=tk.DoubleVar(value=0.)
        self._events=queue.Queue()
        self._cancel=threading.Event()
        self._busy=False
        self._report=None
        self._preview_photo=None

        # Layout reserves the bottom toolbar BEFORE allocating expanding space.
        footer=tk.Frame(self,bg=BG)
        footer.pack(side='bottom',fill='x',padx=18,pady=(5,12))
        top=tk.Frame(self,bg=BG)
        top.pack(fill='x',padx=20,pady=(17,7))
        tk.Label(top,text='✦ HIGHLIGHT FINDER',bg=BG,fg=ACCENT,
                 font=('Segoe UI',18,'bold')).pack(anchor='w')
        tk.Label(top,text='Motion/detail scoring, not a trained neural model. Independent of Abyss OCR and Full Run.',
                 bg=BG,fg=MUTED,font=('Segoe UI',9)).pack(anchor='w')
        source_row=tk.Frame(self,bg=CARD,padx=12,pady=10)
        source_row.pack(fill='x',padx=18,pady=(3,6))
        tk.Label(source_row,text='VIDEO',bg=CARD,fg=ACCENT2,
                 font=('Segoe UI',9,'bold')).pack(anchor='w')
        select_row=tk.Frame(source_row,bg=CARD)
        select_row.pack(fill='x',pady=(4,3))
        tk.Entry(select_row,textvariable=self.source_var,bg=CARD2,fg=TEXT,
                 state='readonly',readonlybackground=CARD2,
                 relief='flat').pack(side='left',fill='x',expand=True,ipady=7)
        tk.Button(select_row,text='Browse Video',command=self.browse_video,
                  bg=CARD2,fg=TEXT,relief='flat',padx=11,pady=8).pack(side='left',padx=(8,0))
        tk.Label(source_row,text='Clip length (seconds)',bg=CARD,fg=MUTED).pack(
            side='left',padx=(0,5))
        ttk.Combobox(source_row,textvariable=self.length_var,
                     values=('6','8','10','15'),width=7,state='readonly').pack(
                         side='left',padx=(0,20))
        tk.Label(source_row,text='Max highlights',bg=CARD,fg=MUTED).pack(
            side='left',padx=(0,5))
        ttk.Combobox(source_row,textvariable=self.max_var,
                     values=('5','10','15','20'),width=7,state='readonly').pack(side='left')

        label=tk.Label(self,text='RANKED MOMENTS — review suggestions before export',
                 bg=BG,fg=ACCENT2,font=('Segoe UI',10,'bold'),anchor='w')
        label.pack(fill='x',padx=20,pady=(7,4))
        tree_frame=tk.Frame(self,bg=BG)
        tree_frame.pack(fill='both',expand=True,padx=18)
        self.table=ttk.Treeview(tree_frame,show='headings',selectmode='extended',
                 columns=('moment','from','to','score','activity'))
        for column,name,width in (
            ('moment','PEAK',110),('from','START',95),('to','END',95),
            ('score','ACTIVITY',90),('activity','WHAT WAS DETECTED',370)):
            self.table.heading(column,text=name)
            self.table.column(column,width=width,stretch=(column=='activity'))
        self.table.pack(side='left',fill='both',expand=True)
        scrollbar=ttk.Scrollbar(tree_frame,orient='vertical',command=self.table.yview)
        scrollbar.pack(side='right',fill='y')
        self.table.configure(yscrollcommand=scrollbar.set)
        self.table.bind('<<TreeviewSelect>>',lambda event:self._select_status())
        self.table.bind('<Double-1>',lambda event:self.preview_frame())
        tk.Label(self,text='Double-click a highlight or use Preview Frame to inspect it in a separate window.',
                 bg=BG,fg=MUTED,font=('Segoe UI',9),anchor='w').pack(
                 fill='x',padx=20,pady=(6,4))
        actions=tk.Frame(footer,bg=BG)
        actions.pack(fill='x')
        self.scan_button=tk.Button(actions,text='ANALYZE VIDEO',command=self.analyze,
                 bg=ACCENT,fg='#101019',font=('Segoe UI',10,'bold'),
                 relief='flat',padx=14,pady=10)
        self.scan_button.pack(side='left',padx=(0,8))
        self.preview_button=tk.Button(actions,text='Preview Frame',command=self.preview_frame,
                 bg=CARD2,fg=TEXT,relief='flat',padx=13,pady=10)
        self.preview_button.pack(side='left',padx=(0,8))
        self.select_button=tk.Button(actions,text='Select All',command=self.select_all,
                 bg=CARD2,fg=TEXT,relief='flat',padx=13,pady=10)
        self.select_button.pack(side='left')
        self.export_button=tk.Button(actions,text='EXPORT SELECTED CLIPS',command=self.export,
                 bg=GREEN,fg='#101019',font=('Segoe UI',10,'bold'),
                 relief='flat',padx=17,pady=10)
        self.export_button.pack(side='right')
        self.cancel_button=tk.Button(footer,text='Cancel Scan / Export',command=self.cancel,
                 bg=CARD2,fg=TEXT,relief='flat',state='disabled',pady=5)
        self.cancel_button.pack(fill='x',pady=(6,4))
        ttk.Progressbar(footer,variable=self.progress_var,
                 maximum=100,mode='determinate').pack(fill='x',ipady=3,pady=(0,5))
        tk.Label(footer,textvariable=self.status_var,bg=BG,fg=ACCENT2,
                 justify='left',anchor='w',font=('Segoe UI',9),
                 wraplength=980).pack(fill='x')
        self.after(120,self._poll)

    @staticmethod
    def _clock(seconds):
        seconds=max(0.,float(seconds))
        minutes=int(seconds//60)
        return f'{minutes:02d}:{seconds%60:05.2f}'

    def _busy_state(self,busy):
        self._busy=bool(busy)
        state='disabled' if busy else 'normal'
        for button in (self.scan_button,self.export_button,self.preview_button,
                       self.select_button):
            button.configure(state=state)
        self.cancel_button.configure(state='normal' if busy else 'disabled')

    def _work(self,kind,action):
        if self._busy:return
        self._busy_state(True)
        def run():
            try:
                data=action()
                self._events.put((kind,data))
            except Exception as exc:
                self._events.put(('error',str(exc)))
        threading.Thread(target=run,daemon=True).start()

    def browse_video(self):
        path=filedialog.askopenfilename(parent=self,title='Choose a gameplay video',
                  filetypes=[('Video','*.mp4 *.mkv *.mov *.avi *.webm *.m4v'),
                             ('All files','*.*')])
        if path:
            self.source_var.set(path)
            self._report=None
            self.progress_var.set(0)
            self.status_var.set('Video selected. Click ANALYZE VIDEO.')
            self.table.delete(*self.table.get_children())
            self._preview_photo=None

    def analyze(self):
        path=self.source_var.get().strip()
        if not Path(path).is_file():
            messagebox.showinfo('Highlight Finder','Choose an existing video first.',parent=self)
            return
        try:
            limit=int(self.max_var.get())
            length=float(self.length_var.get())
        except ValueError:
            messagebox.showerror('Highlight Finder','Choose valid clip settings.',parent=self)
            return
        self._cancel.clear()
        self.progress_var.set(0)
        self._report=None
        self.table.delete(*self.table.get_children())
        self.status_var.set('Analyzing motion and visual detail. No OCR is involved.')
        self._work('scan',lambda:quality_engine.highlight_finder_scan(
            path,limit=limit,clip_seconds=length,cancel=self._cancel,
            progress=lambda pct,msg:self._events.put(('progress',(pct,msg)))))

    def _chosen(self):
        if not self._report:return []
        highlights=self._report['highlights']
        return [highlights[int(i)] for i in sorted(self.table.selection(),key=int)
                if int(i)<len(highlights)]

    def _select_status(self):
        if not self._busy and self._report:
            self.status_var.set(f'{len(self._chosen())} of {len(self._report["highlights"])} '
                                'highlight suggestions selected for clip export.')

    def select_all(self):
        rows=self.table.get_children()
        if rows:self.table.selection_set(*rows)
        self._select_status()

    def preview_frame(self):
        selected=self._chosen()
        if not selected:
            messagebox.showinfo('Highlight Finder','Select a highlight first.',parent=self)
            return
        if self._busy:return
        at=float(selected[0]['at'])
        source=self._report['source']
        self.status_var.set('Generating a preview frame at '+self._clock(at))
        def render():
            import io
            ffmpeg=quality_engine.engine.get_ffmpeg()
            cmd=[str(ffmpeg),'-hide_banner','-loglevel','error',
                 '-nostdin','-ss',f'{at:.3f}','-i',source,
                 '-frames:v','1','-f','image2pipe','-vcodec','png','pipe:1']
            proc=subprocess.run(cmd,stdin=subprocess.DEVNULL,
                 capture_output=True,timeout=40,
                 creationflags=quality_engine._cazy_subprocess_flags())
            if proc.returncode or not proc.stdout:
                raise RuntimeError('FFmpeg could not preview the selected moment: '+
                    proc.stderr.decode('utf-8','replace')[-750:])
            with Image.open(io.BytesIO(proc.stdout)) as picture:
                picture.thumbnail((900,490))
                return picture.convert('RGB').copy()
        self._work('preview',render)

    def cancel(self):
        self._cancel.set()
        self.status_var.set('Stopping at the next safe checkpoint…')

    def export(self):
        chosen=self._chosen()
        if not chosen:
            messagebox.showinfo('Highlight Finder','Select some highlights first.',parent=self)
            return
        folder=filedialog.askdirectory(parent=self,title='Export separate highlight MP4 clips')
        if not folder:return
        self._cancel.clear()
        self.progress_var.set(0)
        self.status_var.set(f'Exporting {len(chosen)} reviewed highlight MP4s…')
        source=self._report['source']
        self._work('export',lambda:quality_engine.export_highlight_clips(
            source,chosen,folder,cancel=self._cancel,
            progress=lambda pct,msg:self._events.put(('progress',(pct,msg)))))

    def _poll(self):
        if not self.winfo_exists():return
        try:
            while True:
                kind,data=self._events.get_nowait()
                if kind=='progress':
                    pct,msg=data
                    self.progress_var.set(max(0.,min(100.,float(pct)*100)))
                    self.status_var.set(str(msg))
                    continue
                self._busy_state(False)
                if kind=='scan':
                    self._report=data
                    for i,item in enumerate(data['highlights']):
                        self.table.insert('',tk.END,iid=str(i),values=(
                            self._clock(item['at']),self._clock(item['start']),
                            self._clock(item['end']),f'{item["score"]:.1f}',
                            item['description']))
                    self.select_all()
                    self.status_var.set(
                        f'{data["found"]} candidates from {data["frames_analyzed"]} '
                        'sampled frames. These are visual-motion suggestions, '
                        'not confirmed bursts or dodges. Review before export.')
                elif kind=='preview':
                    window=tk.Toplevel(self)
                    window.title('Cazy Highlight Finder — Frame Preview')
                    window.configure(bg=BG)
                    self._preview_window=window
                    self._preview_photo=ImageTk.PhotoImage(data,master=window)
                    tk.Label(window,image=self._preview_photo,bg=BG).pack(padx=14,pady=14)
                    tk.Button(window,text='Close Preview',command=window.destroy,
                              bg=CARD2,fg=TEXT,relief='flat',padx=16,pady=8).pack(
                                  pady=(0,12))
                    self.status_var.set('Preview ready in separate window. Review clip timestamps before export.')
                elif kind=='export':
                    self.progress_var.set(100)
                    self.status_var.set(f'Exported {data["count"]} highlights to {data["folder"]}')
                    messagebox.showinfo('Highlight Finder',
                        f'Exported {data["count"]} separate MP4 clips.\n\n'+
                        data['folder'],parent=self)
                elif kind=='error':
                    self.status_var.set('Highlight Finder: '+str(data)[:700])
                    messagebox.showerror('Highlight Finder',str(data)[-1500:],parent=self)
        except queue.Empty:
            pass
        self.after(120,self._poll)


class MusicHunterWindow(tk.Toplevel):
    """Online music discovery beta. Search/download work on a background thread."""

    def __init__(self, owner):
        super().__init__(owner)
        self.owner=owner
        self.title('Cazy Music Hunter — Fresh Battle Music (Beta)')
        self.geometry('1080x780')
        self.minsize(830,650)
        self.configure(bg=BG)
        self.transient(owner.winfo_toplevel())
        self.query_var=tk.StringVar(value='epic orchestral boss battle instrumental copyright free')
        self.months_var=tk.StringVar(value='6')
        default=quality_engine.music_hunter_library_path()
        self.folder_var=tk.StringVar(value=owner.music_var.get() or str(default))
        self.status_var=tk.StringVar(value='Ready. Results are recent uploads; music rights must be verified.')
        self.permission_var=tk.BooleanVar(value=False)
        self.pasted_url_var=tk.StringVar(value='')
        self._busy=False
        self._results=[]
        self._messages=queue.Queue()
        self._batch_cancel=threading.Event()
        self.progress_var=tk.DoubleVar(value=0.0)
        self.selected_count_var=tk.StringVar(value='0 tracks selected')
        # Reserve the entire download/action panel BEFORE the expanding song table.
        # This keeps the big MP3 button visible even on shorter displays.
        self.footer=tk.Frame(self,bg=BG)
        self.footer.pack(side='bottom',fill='x',padx=18,pady=(4,8))
        top=tk.Frame(self,bg=BG)
        top.pack(fill='x',padx=20,pady=(18,8))
        tk.Label(top,text='♫ MUSIC HUNTER',font=('Segoe UI',18,'bold'),
                 fg=ACCENT,bg=BG).pack(anchor='w')
        tk.Label(top,text='Freshness-first discovery • Search recent uploads • Import authorized audio',
                 font=('Segoe UI',10),fg=MUTED,bg=BG).pack(anchor='w')
        controls=tk.Frame(self,bg=CARD,padx=13,pady=12)
        controls.pack(fill='x',padx=20,pady=5)
        tk.Label(controls,text='Describe the track or genre',font=('Segoe UI',9),
                 fg=MUTED,bg=CARD).grid(row=0,column=0,sticky='w')
        tk.Entry(controls,textvariable=self.query_var,fg=TEXT,bg=CARD2,
                 insertbackground=TEXT,relief='flat',font=('Segoe UI',10)).grid(
                     row=1,column=0,sticky='ew',ipady=8,padx=(0,8))
        tk.Label(controls,text='Last N months',font=('Segoe UI',9),
                 fg=MUTED,bg=CARD).grid(row=0,column=1,sticky='w')
        combo=ttk.Combobox(controls,textvariable=self.months_var,
                           values=('1','3','6','12'),state='readonly',width=7)
        combo.grid(row=1,column=1,sticky='ew',padx=5)
        self.search_button=tk.Button(controls,text='SEARCH NEWEST',command=self.search,
            bg=ACCENT,fg='#101019',font=('Segoe UI',9,'bold'),relief='flat',padx=8,pady=6)
        self.search_button.grid(row=1,column=2,padx=8)
        controls.columnconfigure(0,weight=1)
        tk.Label(self,text='Songs are sorted by verified upload date; a recent upload may be an older composition.',
                 font=('Segoe UI',9),fg=YELLOW,bg=BG).pack(anchor='w',padx=21,pady=(4,8))
        tk.Label(self,textvariable=self.status_var,bg=BG,fg=ACCENT2,
                 font=('Segoe UI',9),anchor='w',wraplength=890,
                 justify='left').pack(fill='x',padx=20,pady=(0,6))
        table_frame=tk.Frame(self,bg=BG)
        table_frame.pack(fill='both',expand=True,padx=20)
        self.table=ttk.Treeview(table_frame,
              columns=('date','song','creator','rights'),show='headings',selectmode='extended')
        for col,label,width in (
            ('date','UPLOADED',105),('song','SONG',360),
            ('creator','CHANNEL',150),('rights','LICENSE INFO',200)):
            self.table.heading(col,text=label)
            self.table.column(col,width=width,stretch=(col=='song'))
        self.table.pack(side='left',fill='both',expand=True)
        sb=ttk.Scrollbar(table_frame,orient='vertical',command=self.table.yview)
        sb.pack(side='right',fill='y')
        self.table.configure(yscrollcommand=sb.set)
        self.table.bind('<Double-1>',lambda event:self.preview())
        self.table.bind('<<TreeviewSelect>>',lambda event:self._update_selection())
        actions=tk.Frame(self.footer,bg=BG)
        actions.pack(fill='x',padx=20,pady=(10,5))
        self.select_all_button=tk.Button(actions,text='SELECT ALL SONGS',command=self.select_all,
                 bg=ACCENT,fg='#101019',font=('Segoe UI',9,'bold'),relief='flat',padx=13,pady=9)
        self.select_all_button.pack(side='left',padx=(0,8))
        tk.Button(actions,text='Clear Selection',command=self.clear_selection,
                 bg=CARD2,fg=TEXT,relief='flat',padx=10,pady=9).pack(side='left',padx=(0,8))
        tk.Label(actions,textvariable=self.selected_count_var,bg=BG,fg=ACCENT2,
                 font=('Segoe UI',9,'bold')).pack(side='right',padx=5)
        for label,callback in (
            ('Open Selected Preview',self.preview),
            ('Install / Update Music Tools',self.install_tools)):
            tk.Button(actions,text=label,command=callback,bg=CARD2,fg=TEXT,
                      relief='flat',padx=12,pady=7).pack(side='left',padx=(0,8))
        link_row=tk.Frame(self.footer,bg=BG)
        link_row.pack(fill='x',padx=20,pady=(3,3))
        tk.Label(link_row,text='Or paste video URL:',bg=BG,fg=MUTED).pack(side='left')
        tk.Entry(link_row,textvariable=self.pasted_url_var,bg=CARD2,fg=TEXT,
                 insertbackground=TEXT,relief='flat').pack(side='left',fill='x',expand=True,padx=8,ipady=6)
        self.permission_check=tk.Checkbutton(self.footer,
            text='I own this track or have permission to download and reuse the selected audio.',
            variable=self.permission_var,bg=BG,fg=TEXT,activebackground=BG,
            activeforeground=TEXT,selectcolor=CARD2,anchor='w',
            font=('Segoe UI',9))
        self.permission_check.pack(anchor='w',padx=20,pady=(5,4))
        folder_row=tk.Frame(self.footer,bg=BG)
        folder_row.pack(fill='x',padx=20)
        tk.Label(folder_row,text='MP3 library:',bg=BG,fg=MUTED).pack(side='left')
        tk.Entry(folder_row,textvariable=self.folder_var,
                 state='readonly',readonlybackground=CARD2,
                 bg=CARD2,fg=TEXT,relief='flat').pack(side='left',fill='x',
                                                   expand=True,padx=8,ipady=5)
        tk.Button(folder_row,text='Choose Folder',command=self.choose_folder,
                  bg=CARD2,fg=TEXT,relief='flat',padx=9,pady=6).pack(side='left')
        self.download_button=tk.Button(self.footer,text='⬇ DOWNLOAD ALL SELECTED → MP3 → CAZY MUSIC FOLDER',
                 command=self.download,bg=ACCENT,fg='#101019',relief='flat',
                 font=('Segoe UI',12,'bold'),padx=14,pady=14)
        self.download_button.pack(fill='x',padx=6,pady=(9,4),ipady=4)
        self.progress_bar=ttk.Progressbar(self.footer,orient='horizontal',
                 maximum=100,mode='determinate',variable=self.progress_var)
        self.progress_bar.pack(fill='x',padx=6,pady=(1,4),ipady=3)
        self.cancel_batch_button=tk.Button(self.footer,text='STOP AFTER CURRENT SONG',
                 command=self.cancel_import,bg=CARD2,fg=TEXT,relief='flat',pady=7,
                 state='disabled')
        self.cancel_batch_button.pack(fill='x',padx=6,pady=(1,0))

        self.after(150,self._poll)

    def _set_busy(self,busy):
        self._busy=bool(busy)
        state='disabled' if busy else 'normal'
        self.search_button.configure(state=state)
        self.download_button.configure(state=state)
        self.select_all_button.configure(state=state)
        self.cancel_batch_button.configure(state='normal' if busy else 'disabled')

    def _selected(self):
        selection=self.table.selection()
        if not selection:return None
        index=int(selection[0])
        return self._results[index] if 0<=index<len(self._results) else None

    def _selected_items(self):
        indices=sorted(int(i) for i in self.table.selection())
        return [self._results[i] for i in indices if 0<=i<len(self._results)]

    def _update_selection(self):
        count=len(self._selected_items())
        self.selected_count_var.set(f'{count} song'+('s' if count!=1 else '')+' selected')

    def select_all(self):
        items=self.table.get_children()
        if items:self.table.selection_set(*items)
        self._update_selection()

    def clear_selection(self):
        self.table.selection_remove(*self.table.selection())
        self._update_selection()

    def cancel_import(self):
        self._batch_cancel.set()
        self.status_var.set('Stopping after the current MP3 conversion finishes…')

    def _work(self,kind,action):
        if self._busy:return
        self._set_busy(True)
        def run():
            try:
                result=action()
                self._messages.put((kind,result))
            except Exception as exc:
                self._messages.put(('error',str(exc)))
        threading.Thread(target=run,daemon=True).start()

    def search(self):
        query=self.query_var.get().strip()
        try:months=int(self.months_var.get())
        except ValueError:
            messagebox.showerror('Music Hunter','Choose a valid time window.',parent=self)
            return
        self._results=[]
        for child in self.table.get_children():
            self.table.delete(child)
        self.status_var.set('Searching and verifying dates…')
        self._work('search',lambda:quality_engine.music_hunter_search(
            query,months=months,limit=10,return_report=True,
            progress=lambda message:self._messages.put(('progress',message))))

    def preview(self):
        import webbrowser
        item=self._selected()
        if item:
            webbrowser.open(item['url'])
        else:
            messagebox.showinfo('Music Hunter','Select a song first.',parent=self)

    def choose_folder(self):
        folder=filedialog.askdirectory(parent=self,title='Choose MP3 music library')
        if folder:self.folder_var.set(folder)

    def install_tools(self):
        if self._busy:return
        import sys
        self.status_var.set('Installing yt-dlp for local music discovery…')
        def install():
            completed=subprocess.run(
                [sys.executable,'-m','pip','install','--disable-pip-version-check','-U','yt-dlp'],
                stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                timeout=240,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if completed.returncode:
                raise RuntimeError('yt-dlp installation failed: '+
                    completed.stdout.decode('utf-8','replace')[-1300:])
            return 'yt-dlp installed. Click SEARCH NEWEST to discover recent music.'
        self._work('installed',install)

    def download(self):
        pasted=self.pasted_url_var.get().strip()
        urls=[pasted] if pasted else [item['url'] for item in self._selected_items()]
        if not urls:
            messagebox.showinfo('Music Hunter',
                'Click SELECT ALL SONGS, choose specific rows, or paste a YouTube video URL.',
                parent=self)
            return
        if not self.permission_var.get():
            messagebox.showinfo('Music Hunter',
                'Confirm that you own these songs or have permission to download and reuse them.',
                parent=self)
            return
        folder=self.folder_var.get()
        if not folder:
            messagebox.showinfo('Music Hunter','Choose a music library folder.',parent=self)
            return
        self._batch_cancel.clear()
        self.progress_var.set(0)
        self.status_var.set(f'Preparing {len(urls)} selected MP3 import(s)…')
        self._work('batch',lambda:quality_engine.music_hunter_import_batch(
            urls,folder,cancel=self._batch_cancel,
            progress=lambda i,n,message:self._messages.put(
                ('batch_progress',(i,n,message)))))

    def _poll(self):
        if not self.winfo_exists():return
        try:
            while True:
                kind,data=self._messages.get_nowait()
                if kind=='progress':
                    self.status_var.set(str(data))
                    continue
                if kind=='batch_progress':
                    number,total,message=data
                    self.progress_var.set(100*number/max(total,1))
                    self.status_var.set(f'{number}/{total} · {message}')
                    continue
                self._set_busy(False)
                if kind=='search':
                    report=data if isinstance(data,dict) else {'results':data}
                    self._results=list(report.get('results') or [])
                    for i,item in enumerate(self._results):
                        self.table.insert('',tk.END,iid=str(i),values=(
                            item['upload_date'],item['title'],
                            item['channel'],item['license']))
                    self.select_all()
                    self.status_var.set(str(report.get('message') or
                        f'{len(self._results)} recent tracks discovered.'))
                elif kind=='batch':
                    folder=data['library']
                    self.owner.music_var.set(folder)
                    self.owner.save()
                    self.owner.refresh()
                    downloaded=len(data['downloaded'])
                    skipped=len(data['skipped'])
                    failed=len(data['failed'])
                    self.progress_var.set(100 if not data['cancelled'] else self.progress_var.get())
                    summary=(f'{downloaded} MP3(s) added • {skipped} already present/duplicate'
                             f' • {failed} failed.'+
                             (' Stopped early.' if data['cancelled'] else ''))
                    self.status_var.set(summary+'\nFolder: '+folder)
                    if failed:
                        details='\n'.join(x['error'][:120] for x in data['failed'][:3])
                        messagebox.showwarning('Music Hunter Import',
                            summary+'\n\n'+details,parent=self)
                    else:
                        messagebox.showinfo('Music Hunter Import',
                            summary+'\n\nSaved to: '+folder,parent=self)
                elif kind=='installed':
                    self.status_var.set(str(data))
                elif kind=='error':
                    self.status_var.set('Music Hunter error: '+str(data)[:800])
                    messagebox.showerror('Music Hunter',str(data)[-1500:],parent=self)
        except queue.Empty:
            pass
        self.after(150,self._poll)


if __name__=='__main__':
    Studio().mainloop()
