"""Cazy Studio: headless project model, FFmpeg pipeline and project serialization.
Designed for Windows Python 3.11; can be unit-tested independently of the GUI.
"""
from __future__ import annotations
import copy
from functools import lru_cache
import unicodedata
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Callable

VIDEO_EXTENSIONS = {'.mp4', '.mov', '.mkv', '.avi', '.webm', '.m4v'}
AUDIO_EXTENSIONS = {'.mp3', '.wav', '.m4a', '.aac', '.flac', '.ogg', '.opus'}
IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tiff'}
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | IMAGE_EXTENSIONS


def kind_for(path: str) -> str:
    extension = Path(path).suffix.lower()
    if extension in IMAGE_EXTENSIONS:
        return 'image'
    if extension in AUDIO_EXTENSIONS:
        return 'audio'
    if extension in VIDEO_EXTENSIONS:
        return 'video'
    return 'unknown'


class ExportTimeEstimate:
    """Wall-clock ETA from reported weighted pipeline progress, not frame count."""
    def __init__(self, now):
        self.started=float(now)
        self.last_advance=float(now)
        self.progress=0.0
        self.samples=[(float(now),0.0)]

    def observe(self, now, progress):
        now=float(now)
        pct=max(0.,min(100.,float(progress)))
        if not math.isfinite(pct) or pct<=self.progress:return
        self.progress=pct
        self.last_advance=now
        # Sample at most twice per second; keep the starting anchor until enough history exists.
        if now-self.samples[-1][0]>=.5:
            self.samples.append((now,pct))
        while len(self.samples)>2 and self.samples[1][0]<now-45:
            self.samples.pop(0)

    def read(self,now):
        now=float(now)
        elapsed=max(0.,now-self.started)
        if self.progress>=100:
            return elapsed,0.,None
        if elapsed<5 or self.progress<1 or now-self.last_advance>15:
            return elapsed,None,None
        t,p=self.samples[0]
        recent_dt=self.last_advance-t
        recent_dp=self.progress-p
        if recent_dt<=0 or recent_dp<=0:return elapsed,None,None
        overall=self.progress/max(elapsed,.001)
        recent=recent_dp/recent_dt
        # Mix recent throughput with the full-run average; stage weights are heuristic.
        rate=.65*recent+.35*overall
        if rate<=0:return elapsed,None,None
        return elapsed,(100-self.progress)/rate,rate*60


def export_clock(seconds):
    seconds=max(0,int(seconds+.5))
    h,rem=divmod(seconds,3600)
    m,s=divmod(rem,60)
    return f'{h:d}:{m:02d}:{s:02d}' if h else f'{m:02d}:{s:02d}'


def _quiet_process_flags() -> int:
    # Console utilities must not flash a window in a GUI-only Windows process.
    return getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0


def get_ffmpeg() -> str:
    ff = shutil.which('ffmpeg')
    if ff:
        return ff
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        raise RuntimeError('FFmpeg not available. Run Setup_Cazy_Studio.bat.') from exc


def get_ffprobe() -> str | None:
    return shutil.which('ffprobe')


@dataclass
class MediaInfo:
    duration: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    has_audio: bool = False
    kind: str = 'unknown'


def probe(path: str) -> MediaInfo:
    path = os.path.abspath(path)
    k = kind_for(path)
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    if k == 'unknown':
        raise ValueError('Unsupported media format: ' + Path(path).suffix)
    if k == 'image':
        from PIL import Image
        with Image.open(path) as im:
            w, h = im.size
        return MediaInfo(5.0, w, h, 0, False, k)

    fp = get_ffprobe()
    if fp:
        cmd = [fp, '-v', 'error', '-show_entries', 'format=duration:stream=codec_type,width,height,avg_frame_rate', '-of', 'json', path]
        r = subprocess.run(cmd, capture_output=True, text=True, errors='replace', timeout=30,
                           creationflags=_quiet_process_flags())
        if r.returncode == 0:
            try:
                raw = json.loads(r.stdout)
                d = float(raw.get('format', {}).get('duration') or 0)
                w = h = 0
                fps = 0.0
                has_audio = False
                for s in raw.get('streams', []):
                    if s.get('codec_type') == 'audio':
                        has_audio = True
                    if s.get('codec_type') == 'video' and not w:
                        w, h = int(s.get('width') or 0), int(s.get('height') or 0)
                        rat = s.get('avg_frame_rate') or '0/1'
                        try:
                            a,b = rat.split('/')
                            fps = float(a) / float(b) if float(b) else 0
                        except (ValueError, ZeroDivisionError):
                            pass
                if d > 0:
                    return MediaInfo(d, w, h, fps, has_audio, k)
            except (ValueError, KeyError, TypeError):
                pass

    # FFmpeg's probe is available even when no standalone ffprobe binary is bundled.
    r = subprocess.run([get_ffmpeg(), '-hide_banner', '-i', path], capture_output=True, text=True,
                       errors='replace', timeout=35, creationflags=_quiet_process_flags())
    s = r.stderr
    m = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', s)
    duration = float(m.group(1))*3600 + float(m.group(2))*60 + float(m.group(3)) if m else 0
    dims = re.search(r'Video:.*?\b(\d{2,5})x(\d{2,5})\b', s)
    w, h = (int(dims.group(1)), int(dims.group(2))) if dims else (0, 0)
    fpsm = re.search(r'\b(\d+(?:\.\d+)?)\s+fps\b', next((ln for ln in s.splitlines() if 'Video:' in ln and 'fps' in ln), ''))
    return MediaInfo(duration, w, h, float(fpsm.group(1)) if fpsm else 0,
                     bool(re.search(r'\bAudio:', s)), k)


@dataclass
class Clip:
    path: str
    kind: str
    start: float = 0.0
    end: float = 5.0
    speed: float = 1.0
    volume: float = 1.0
    caption: str = ''
    caption_x: float = 0.5
    caption_y: float = 0.8
    caption_scale: float = 1.0
    foreground_scale: float = 1.65
    foreground_x: float = 0.5
    foreground_y: float = 0.5

    @property
    def duration(self) -> float:
        return max(0, self.end - self.start) / self.speed

    @property
    def label(self) -> str:
        return Path(self.path).stem

    def validate(self) -> None:
        if self.kind not in ('video', 'image'):
            raise ValueError('Only video and image clips can be placed on the video timeline.')
        if not (0.10 <= self.speed <= 4):
            raise ValueError('Clip speed must be between 0.10 and 4.00.')
        if not (0 <= self.volume <= 2):
            raise ValueError('Clip volume must be between 0 and 2.')
        if self.start < 0 or self.end <= self.start or self.end - self.start < 0.08:
            raise ValueError('Clip trim is invalid (minimum 0.08 seconds).')
        if not os.path.exists(self.path):
            raise FileNotFoundError(self.path)


@dataclass
class Project:
    name: str = 'Untitled project'
    clips: list[Clip] = field(default_factory=list)
    music_path: str = ''
    music_volume: float = 0.28
    music_offset: float = 0
    width: int = 1280
    height: int = 720
    fps: int = 30
    crf: int = 20
    canvas_mode: str = 'black'
    canvas_blur: float = 50.0
    canvas_brightness: float = 85.0
    render_pipeline: str = 'NVIDIA Fast'
    render_sampling: str = 'Every output frame'
    render_quality: str = 'High'
    template_clip_defaults: dict = field(default_factory=dict)
    template_name: str = ''
    vector_motion: dict = field(default_factory=dict)

    @property
    def duration(self) -> float:
        return sum(c.duration for c in self.clips)

    def clip_at(self, timestamp: float) -> tuple[int, Clip | None, float]:
        pos = 0.0
        for i, clip in enumerate(self.clips):
            if timestamp < pos + clip.duration or (i == len(self.clips)-1 and timestamp <= pos + clip.duration):
                return i, clip, max(0.0, min(clip.duration, timestamp-pos))
            pos += clip.duration
        return -1, None, 0.0

    def position_of(self, index: int) -> float:
        return sum(c.duration for c in self.clips[:index])

    def to_json(self) -> str:
        return json.dumps({'format': 'cazy-studio', 'version': 1, **asdict(self)}, ensure_ascii=False, indent=2)

    @classmethod
    def from_json(cls, data: str) -> 'Project':
        src = json.loads(data)
        if src.get('format') != 'cazy-studio' or src.get('version') != 1:
            raise ValueError('Unrecognized Cazy Studio project file.')
        clips = [Clip(**{k:v for k,v in c.items() if k in Clip.__dataclass_fields__}) for c in src.get('clips', [])]
        fields = {k:v for k,v in src.items() if k in cls.__dataclass_fields__ and k != 'clips'}
        return cls(clips=clips, **fields)


TEMPLATE_QUALITIES={'High':17,'Balanced':21,'Smaller File':27,'TikTok Optimized':17,'TikTok Ultra':15,'TikTok Maximum':13}
TIKTOK_BITRATES={'TikTok Optimized':12,'TikTok Ultra':20,'TikTok Maximum':35}
TEMPLATE_PIPELINES=('NVIDIA Fast','AI Anime (Real-ESRGAN)','AI General (Real-ESRGAN)',
                    'RIFE AI + Anime','Standard editor')
TEMPLATE_SAMPLING=('Fast (30 FPS)','Balanced (60 FPS)','Every output frame')
TEMPLATE_STYLE_FIELDS=('caption_x','caption_y','caption_scale','foreground_scale','foreground_x','foreground_y')


VECTOR_MOTION_PRESETS={
    'Off': dict(enabled=False,amount=85,shutter=270,sensitivity=70,max_distance=32,ghost_guard=80,quality='High',scene_guard=True,edge_protection=False),
    'Smooth': dict(enabled=True,amount=40,shutter=180,sensitivity=50,max_distance=20,ghost_guard=85,quality='Balanced',scene_guard=True,edge_protection=False),
    'TikTok Silky': dict(enabled=True,amount=85,shutter=270,sensitivity=70,max_distance=40,ghost_guard=80,quality='High',scene_guard=True,edge_protection=False),
    'Anime Ultra': dict(enabled=True,amount=120,shutter=360,sensitivity=85,max_distance=56,ghost_guard=80,quality='Ultra',scene_guard=True,edge_protection=False),
    'Extreme': dict(enabled=True,amount=180,shutter=360,sensitivity=95,max_distance=80,ghost_guard=60,quality='Ultra',scene_guard=True,edge_protection=False),
}


def vector_motion_validate(raw):
    if not isinstance(raw,dict):raise ValueError('Invalid vector motion settings.')
    data=dict(VECTOR_MOTION_PRESETS['Off'])
    for k,lo,hi in (('amount',0,200),('shutter',0,360),('sensitivity',0,100),
                    ('max_distance',1,120),('ghost_guard',0,100)):
        value=float(raw.get(k,data[k]))
        if not math.isfinite(value) or not lo<=value<=hi:raise ValueError('Invalid motion '+k)
        data[k]=value
    for k in ('enabled','scene_guard','edge_protection'):data[k]=bool(raw.get(k,data[k]))
    data['quality']=raw.get('quality',data['quality'])
    if data['quality'] not in ('Fast','Balanced','High','Ultra'):raise ValueError('Invalid motion quality.')
    return data


def vector_motion_active(project):
    data=vector_motion_validate(getattr(project,'vector_motion',{}))
    return data['enabled'] and data['amount']>0 and data['shutter']>0


def template_capture(project,clip=None,include_caption=False):
    defaults=Clip('','image')
    style={key:getattr(clip,key) if clip is not None else project.template_clip_defaults.get(key,getattr(defaults,key))
           for key in TEMPLATE_STYLE_FIELDS}
    if include_caption:
        style['caption']=clip.caption if clip is not None else project.template_clip_defaults.get('caption','')
    return template_validate({'version':1,
        'format':{'width':project.width,'height':project.height,'fps':project.fps},
        'canvas':{'mode':project.canvas_mode,'blur':project.canvas_blur,'brightness':project.canvas_brightness},
        'render':{'pipeline':project.render_pipeline,'sampling':project.render_sampling,'quality':project.render_quality},
        'style':style,'effects':copy.deepcopy(getattr(project,'_cazy_visual_fx',[])),
        'vector_motion':vector_motion_validate(project.vector_motion)})


def template_validate(raw):
    if not isinstance(raw,dict) or raw.get('version')!=1:raise ValueError('Unsupported template format.')
    f,c,r,s=(raw.get(k,{}) for k in ('format','canvas','render','style'))
    if not all(isinstance(x,dict) for x in (f,c,r,s)):raise ValueError('Invalid template settings.')
    w,h,fps=f.get('width'),f.get('height'),f.get('fps')
    if (w,h) not in {(1280,720),(1920,1080),(2560,1440),(3840,2160),(1080,1920),(1440,2560),(2160,3840)} or fps not in (24,30,60,120,240):
        raise ValueError('Unsupported template resolution or FPS.')
    if c.get('mode') not in ('black','blur'):raise ValueError('Invalid canvas mode.')
    if r.get('pipeline') not in TEMPLATE_PIPELINES or r.get('sampling') not in TEMPLATE_SAMPLING or r.get('quality') not in TEMPLATE_QUALITIES:
        raise ValueError('Invalid render settings.')
    def number(value,lo,hi):
        value=float(value)
        if not math.isfinite(value) or not lo<=value<=hi:raise ValueError('Invalid template numeric setting.')
        return value
    defaults=Clip('','image')
    style={key:number(s.get(key,getattr(defaults,key)),.25 if key.endswith('_scale') else 0,4 if key.endswith('_scale') else 1) for key in TEMPLATE_STYLE_FIELDS}
    if 'caption' in s:
        if not isinstance(s['caption'],str):raise ValueError('Invalid template caption.')
        style['caption']=s['caption']
    effects=raw.get('effects',[])
    if not isinstance(effects,list) or len(effects)>24 or not all(isinstance(x,dict) for x in effects):
        raise ValueError('Invalid template effects.')
    return {'version':1,'format':{'width':int(w),'height':int(h),'fps':int(fps)},
            'canvas':{'mode':c['mode'],'blur':number(c.get('blur',50),0,100),'brightness':number(c.get('brightness',85),0,150)},
            'render':{key:r[key] for key in ('pipeline','sampling','quality')},
            'style':style,'effects':copy.deepcopy(effects),'vector_motion':vector_motion_validate(raw.get('vector_motion',{}))}


def template_apply_clip(clip,style):
    for key in TEMPLATE_STYLE_FIELDS:
        if key in style:setattr(clip,key,style[key])
    if 'caption' in style:clip.caption=style['caption']


def template_apply(project,name,raw):
    data=template_validate(raw)
    f,c,r=data['format'],data['canvas'],data['render']
    project.width,project.height,project.fps=f['width'],f['height'],f['fps']
    project.canvas_mode,project.canvas_blur,project.canvas_brightness=c['mode'],c['blur'],c['brightness']
    project.render_pipeline,project.render_sampling,project.render_quality=r['pipeline'],r['sampling'],r['quality']
    project.crf=TEMPLATE_QUALITIES[project.render_quality]
    project._cazy_visual_fx=copy.deepcopy(data['effects'])
    project.template_clip_defaults=copy.deepcopy(data['style'])
    project.vector_motion=copy.deepcopy(data['vector_motion'])
    project.template_name=str(name)
    for clip in project.clips:template_apply_clip(clip,project.template_clip_defaults)


def template_read_library(path):
    path=Path(path)
    if not path.exists():return {}
    data=json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data,dict) or data.get('version')!=1 or not isinstance(data.get('templates'),dict):
        raise ValueError('Invalid template library.')
    return {name:template_validate(item) for name,item in data['templates'].items()}


def template_write_library(path,library):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    data={'version':1,'templates':{name:template_validate(item) for name,item in library.items()}}
    # Never truncate the live library before a successful write.
    fd,tmp=tempfile.mkstemp(prefix='templates-',suffix='.tmp',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:json.dump(data,f,ensure_ascii=False,indent=2)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def add_media(project: Project, path: str) -> Clip:
    info = probe(path)
    if info.kind == 'audio':
        project.music_path = os.path.abspath(path)
        raise ValueError('Audio was assigned as background music. Use the Music controls to edit it.')
    end = 5.0 if info.kind == 'image' else info.duration
    if end < .1:
        raise ValueError('Could not determine the video length.')
    new_clip = Clip(path=os.path.abspath(path), kind=info.kind, start=0, end=end)
    template_apply_clip(new_clip,project.template_clip_defaults)
    project.clips.append(new_clip)
    return new_clip


def split_source_position(project: Project, index: int, timeline_time: float):
    if index < 0 or index >= len(project.clips):
        return None
    old=project.clips[index]
    local=timeline_time-project.position_of(index)
    # Validate in source time, because Clip.validate uses source trim lengths.
    split_src=old.start+local*old.speed
    if not math.isfinite(split_src) or split_src-old.start<.08 or old.end-split_src<.08:
        return None
    return split_src


def split_clip(project: Project, index: int, timeline_time: float) -> bool:
    split_src=split_source_position(project,index,timeline_time)
    if split_src is None:return False
    old=project.clips[index]
    first = copy.deepcopy(old)
    second = copy.deepcopy(old)
    first.end = split_src
    second.start = split_src
    project.clips[index:index+1] = [first, second]
    return True


def fmt_time(t: float) -> str:
    t = max(0., float(t))
    return f'{int(t//60):02d}:{t%60:05.2f}'


def _caption_direction(text):
    for char in text:
        kind=unicodedata.bidirectional(char)
        if kind in ('R','AL'):return 'rtl'
        if kind=='L':return 'ltr'
    return 'ltr'


@lru_cache(maxsize=1)
def _caption_icu():
    """Use system ICU (built into modern Windows 10/11)."""
    import ctypes as c
    from ctypes.util import find_library
    if os.name=='nt':
        lib=c.CDLL('icu.dll',winmode=0x800)
        suffix=''
    else:
        name=find_library('icuuc')
        if not name:raise RuntimeError('System ICU is unavailable')
        lib=c.CDLL(name)
        m=re.search(r'\.(\d+)(?:\.|$)',name)
        suffix='_'+m.group(1) if m else ''
    p16=c.POINTER(c.c_uint16);p32=c.POINTER(c.c_int32)
    def fn(name,restype,*args):
        f=getattr(lib,name+suffix);f.restype=restype;f.argtypes=args;return f
    return (fn('ubidi_open',c.c_void_p),
            fn('ubidi_close',None,c.c_void_p),
            fn('ubidi_setPara',None,c.c_void_p,p16,c.c_int32,c.c_uint8,c.c_void_p,p32),
            fn('ubidi_writeReordered',c.c_int32,c.c_void_p,p16,c.c_int32,c.c_uint16,p32),
            fn('u_shapeArabic',c.c_int32,p16,c.c_int32,p16,c.c_int32,c.c_uint32,p32))


@lru_cache(maxsize=256)
def _caption_visual_text(text,direction):
    """Shape and reorder Unicode only for fonts without native RAQM."""
    import ctypes as c
    if not text:return text
    op,close,setpara,reorder,shape=_caption_icu()
    raw=text.encode('utf-16-le');n=len(raw)//2;cap=n*4+16
    source=(c.c_uint16*n).from_buffer_copy(raw)
    out=(c.c_uint16*cap)();shaped=(c.c_uint16*cap)()
    err=c.c_int32(0);handle=op()
    if not handle:raise RuntimeError('Cannot initialize Unicode bidi layout')
    try:
        setpara(handle,source,n,1 if direction=='rtl' else 0,None,c.byref(err))
        if err.value>0:raise RuntimeError(f'Unicode bidi layout failed: {err.value}')
        count=reorder(handle,out,cap,1|2|8,c.byref(err))
        if err.value>0:raise RuntimeError(f'Unicode bidi reordering failed: {err.value}')
        length=shape(out,count,shaped,cap,4|8,c.byref(err))
        if err.value>0:raise RuntimeError(f'Unicode Arabic shaping failed: {err.value}')
        return c.string_at(shaped,length*2).decode('utf-16-le')
    finally:close(handle)


def _caption_line(text,direction,native):
    if native:return text,{'direction':direction}
    if direction=='rtl' or any(unicodedata.bidirectional(ch) in ('R','AL','AN','RLE','RLO','RLI') for ch in text):
        return _caption_visual_text(text,direction),{}
    return text,{}


def caption_scale_value(value):
    try:value=float(value)
    except (TypeError,ValueError):return 1.0
    return max(.25,min(4.,value)) if math.isfinite(value) else 1.0


def caption_bitmap(text: str, width: int, height: int, *, force_basic=False, scale=1.0):
    """Tight RGBA caption bitmap shared by preview and export."""
    from PIL import Image, ImageDraw, ImageFont, features
    fontpath = next((p for p in [
        os.path.join(os.environ.get('WINDIR', ''), 'Fonts', 'arialbd.ttf'),
        'C:/Windows/Fonts/arialbd.ttf',
        '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
    ] if os.path.exists(p)), None)
    scale=caption_scale_value(scale)
    size = max(5, round(max(20, round(width / 31))*scale))
    native=not force_basic and features.check_feature('raqm')
    layout=ImageFont.Layout.RAQM if native else ImageFont.Layout.BASIC
    try:
        font=ImageFont.truetype(fontpath,size,layout_engine=layout) if fontpath else ImageFont.load_default()
    except OSError:
        font=ImageFont.load_default()
    native=bool(native and getattr(font,'layout_engine',None)==ImageFont.Layout.RAQM)
    stroke = max(1, size // 12)
    draw = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
    lines = []
    for paragraph in text.splitlines()[:4]:
        direction=_caption_direction(paragraph)
        chunk = ''
        for word in paragraph.split():
            trial = (chunk + ' ' + word).strip()
            display,opts=_caption_line(trial,direction,native)
            if chunk and draw.textlength(display,font=font,**opts) > width * .83 * scale:
                lines.append(_caption_line(chunk,direction,native))
                chunk = word
            else:
                chunk = trial
        if chunk:
            lines.append(_caption_line(chunk,direction,native))
    lines = lines[:4]
    if not lines:
        return None
    boxes = [draw.textbbox((0,0),line,font=font,stroke_width=stroke,**opts) for line,opts in lines]
    bw = max(b[2]-b[0] for b in boxes)
    lh = max(round(size*1.3), max(b[3]-b[1] for b in boxes))
    bh = (len(lines)-1)*lh + boxes[-1][3]-boxes[-1][1]
    bitmap = Image.new('RGBA', (max(1,bw), max(1,bh)))
    draw = ImageDraw.Draw(bitmap)
    for i,((line,opts),box) in enumerate(zip(lines,boxes)):
        draw.text(((bw-(box[2]-box[0]))//2-box[0],i*lh-box[1]),line,font=font,
                  fill='white',stroke_width=stroke,stroke_fill=(0,0,0,235),**opts)
    bitmap.thumbnail((width,height),Image.Resampling.LANCZOS)
    return bitmap


def caption_placement(width, height, bitmap_width, bitmap_height, x=.5, y=.8):
    """Normalized center; keep the full text inside the output frame."""
    def axis(total, extent, value, default):
        try: value = float(value)
        except (TypeError, ValueError): value = default
        if not math.isfinite(value): value = default
        return max(0,min(total-extent,round(total*max(0.,min(1.,value))-extent/2)))
    return axis(width,bitmap_width,x,.5),axis(height,bitmap_height,y,.8)


def _generate_caption_png(text: str, path: str, width: int, height: int, x=.5, y=.8, scale=1.0) -> None:
    from PIL import Image
    im = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    bitmap = caption_bitmap(text,width,height,scale=scale)
    if bitmap is not None:
        im.alpha_composite(bitmap,caption_placement(width,height,*bitmap.size,x,y))
    im.save(path)


def _atempo_filter(speed: float) -> str:
    parts = []
    while speed > 2:
        parts.append('atempo=2.0')
        speed /= 2
    while speed < 0.5:
        parts.append('atempo=0.5')
        speed /= 0.5
    parts.append('atempo=%.5f' % speed)
    return ','.join(parts)


def _execute(cmd: list[str], progress: Callable[[str],None]|None, cancel=None) -> None:
    # No shell=True, so imported media paths never execute as commands.
    # FFmpeg is quiet; polling the process keeps Cancel responsive on long renders.
    import time
    with tempfile.TemporaryFile(mode='w+t', encoding='utf-8', errors='replace') as log:
        process = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=log, creationflags=_quiet_process_flags())
        try:
            while process.poll() is None:
                if cancel and cancel.is_set():
                    process.terminate()
                    try: process.wait(timeout=2)
                    except subprocess.TimeoutExpired: process.kill(); process.wait()
                    raise RuntimeError('Export cancelled.')
                time.sleep(.10)
            if process.returncode:
                log.seek(0)
                lines = log.read()[-5500:]
                raise RuntimeError('FFmpeg failed: ' + lines)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def canvas_value(value, low, high, default):
    try:value=float(value)
    except (TypeError,ValueError):return default
    return min(high,max(low,value)) if math.isfinite(value) else default


def canvas_geometry(sw,sh,w,h,clip):
    """Foreground size relative to aspect-preserving fit; center in canvas coordinates."""
    scale=canvas_value(clip.foreground_scale,.25,4.,1.65)
    fit=min(w/max(1,sw),h/max(1,sh))*scale
    fw=max(2,round(sw*fit/2)*2);fh=max(2,round(sh*fit/2)*2)
    cx=canvas_value(clip.foreground_x,0.,1.,.5)
    cy=canvas_value(clip.foreground_y,0.,1.,.5)
    return fw,fh,round((cx*w-fw/2)/2)*2,round((cy*h-fh/2)/2)*2


def canvas_background_size(w,h):
    scale=min(1.,360/min(w,h))
    return max(2,round(w*scale/2)*2),max(2,round(h*scale/2)*2)


def canvas_preview(frame,w,h,clip,project,source_size=None):
    from PIL import Image,ImageOps,ImageFilter,ImageEnhance
    sw,sh=source_size or frame.size
    bw,bh=canvas_background_size(w,h)
    bg=ImageOps.fit(frame.convert('RGB'),(bw,bh),Image.Resampling.BILINEAR)
    blur=canvas_value(project.canvas_blur,0,100,50)
    if blur:bg=bg.filter(ImageFilter.GaussianBlur(min(bw,bh)*.065*blur/100))
    bg=ImageEnhance.Brightness(bg).enhance(canvas_value(project.canvas_brightness,0,150,85)/100)
    bg=bg.resize((w,h),Image.Resampling.BILINEAR)
    fw,fh,x,y=canvas_geometry(sw,sh,w,h,clip)
    bg.paste(frame.resize((fw,fh),Image.Resampling.BILINEAR),(x,y))
    return bg,(fw,fh,x,y)


def canvas_filter(project,clip,info,speed):
    w,h=project.width,project.height
    fw,fh,x,y=canvas_geometry(info.width,info.height,w,h,clip)
    bw,bh=canvas_background_size(w,h)
    blur=canvas_value(project.canvas_blur,0,100,50)
    brightness=canvas_value(project.canvas_brightness,0,150,85)/100
    # Use the same decoded frame on both branches: no second input or audio.
    bg=(f'scale={bw}:{bh}:force_original_aspect_ratio=increase:force_divisible_by=2,'
        f'crop={bw}:{bh},setsar=1,format=yuv420p')
    if blur:bg+=f',gblur=sigma={min(bw,bh)*.065*blur/100:.5f}'
    # luma gain about black (limited-range video), not an additive brightness offset.
    bg+=f",lutyuv=y='clip((val-16)*{brightness:.6f}+16,16,235)',scale={w}:{h}:flags=bilinear"
    return (f'[0:v]setpts=(PTS-STARTPTS)/{speed:.6f},fps={project.fps},split=2[bgsrc][fgsrc];'
            f'[bgsrc]{bg}[bg];[fgsrc]scale={fw}:{fh}:flags=lanczos,setsar=1,format=yuv420p[fg];'
            f'[bg][fg]overlay=x={x}:y={y}:shortest=1,setsar=1,format=yuv420p[vbase]')


def render(project: Project, output: str, progress: Callable[[str,int,int],None]|None = None, cancel=None) -> str:
    if not project.clips:
        raise ValueError('Add at least one video or image clip before exporting.')
    if (project.width, project.height) not in {(1280,720),(1920,1080),(2560,1440),(3840,2160),(1080,1920),(1440,2560),(2160,3840)}:
        raise ValueError('Unsupported export resolution')
    if project.fps not in (24,30,60,120,240):
        raise ValueError('Unsupported framerate')
    for c in project.clips:
        c.validate()
    if project.music_path and not os.path.exists(project.music_path):
        raise FileNotFoundError('Missing music: ' + project.music_path)
    ff = get_ffmpeg()
    output = os.path.abspath(output)
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='cazy_render_') as td:
        parts = []
        count = len(project.clips) + 1 + int(bool(project.music_path))
        for i, clip in enumerate(project.clips):
            if cancel and cancel.is_set():
                raise RuntimeError('Export cancelled.')
            if progress:
                progress(f'Rendering clip {i+1}/{len(project.clips)}: {clip.label}', i, count)
            out = os.path.join(td, f'segment_{i:04d}.mp4')
            source_dur = clip.end - clip.start
            final_dur = clip.duration
            cmd = [ff, '-hide_banner', '-loglevel', 'error', '-y']
            if clip.kind == 'image':
                cmd += ['-loop', '1', '-framerate', str(project.fps), '-t', f'{final_dur:.6f}', '-i', clip.path]
            else:
                cmd += ['-ss', f'{clip.start:.6f}', '-t', f'{source_dur:.6f}', '-i', clip.path]
            info = probe(clip.path)
            idx = 1
            caption_idx = None
            if clip.caption.strip():
                png = os.path.join(td, f'caption_{i:04d}.png')
                _generate_caption_png(clip.caption.strip(), png, project.width, project.height, clip.caption_x, clip.caption_y, clip.caption_scale)
                caption_idx = idx
                cmd += ['-loop','1','-framerate',str(project.fps), '-i', png]
                idx += 1
            audio_idx = None
            if not info.has_audio or clip.kind == 'image':
                audio_idx = idx
                cmd += ['-f','lavfi','-t',f'{final_dur:.6f}', '-i', 'anullsrc=channel_layout=stereo:sample_rate=48000']
                idx += 1
            vf_speed = 1.0 if clip.kind == 'image' else clip.speed
            vf = (f'[0:v]setpts=(PTS-STARTPTS)/{vf_speed:.6f},fps={project.fps},'
                  f'scale={project.width}:{project.height}:force_original_aspect_ratio=decrease,'
                  f'pad={project.width}:{project.height}:(ow-iw)/2:(oh-ih)/2:color=black,'
                  f'setsar=1,format=yuv420p[vbase]')
            if project.canvas_mode=='blur':
                vf=canvas_filter(project,clip,info,vf_speed)
                cmd+=['-filter_complex_threads','1']
            if caption_idx is not None:
                vf += f';[vbase][{caption_idx}:v]overlay=x=0:y=0:shortest=1,format=yuv420p[v]'
            else:
                vf += ';[vbase]null[v]'
            if audio_idx is not None:
                af = f'[{audio_idx}:a]atrim=duration={final_dur:.6f},asetpts=PTS-STARTPTS[a]'
            else:
                af = (f'[0:a]atrim=duration={source_dur:.6f},asetpts=PTS-STARTPTS,'
                      f'{_atempo_filter(clip.speed)},volume={clip.volume:.4f},'
                      f'aresample=48000[a]')
            cmd += ['-filter_complex', vf+';'+af, '-map','[v]','-map','[a]',
                    '-t', f'{final_dur:.6f}', '-r',str(project.fps),
                    '-c:v','libx264','-preset','veryfast','-crf',str(project.crf),
                    '-pix_fmt','yuv420p', '-c:a','aac','-b:a','192k','-ac','2','-ar','48000',
                    '-movflags','+faststart', out]
            _execute(cmd,None,cancel)
            parts.append(out)

        if progress:
            progress('Joining video timeline...', len(project.clips), count)
        joined = os.path.join(td,'joined.mp4')
        if len(parts) == 1:
            shutil.copy2(parts[0],joined)
        else:
            lst = os.path.join(td,'concat.txt')
            with open(lst,'w',encoding='utf-8') as f:
                for p in parts:
                    f.write("file '"+ p.replace('\\','/').replace("'", "'\\''") + "'\n")
            cmd = [ff,'-hide_banner','-loglevel','error','-y','-f','concat','-safe','0','-i',lst,
                   '-c','copy',joined]
            _execute(cmd,None,cancel)

        if project.music_path:
            if progress:
                progress('Mixing background music...', len(project.clips)+1, count)
            music_start = max(0.,project.music_offset)
            # Stream loop enables a short soundtrack to cover longer edits.
            delay = int(music_start * 1000)
            af = (f'[1:a]volume={project.music_volume:.5f},aresample=48000,'
                  f'adelay={delay}:all=1,atrim=duration={project.duration:.6f}[bg];'
                  f'[0:a][bg]amix=inputs=2:duration=first:dropout_transition=0[a]')
            cmd = [ff,'-hide_banner','-loglevel','error','-y','-i',joined,
                   '-stream_loop','-1','-i',project.music_path,
                   '-filter_complex',af,'-map','0:v','-map','[a]','-c:v','copy',
                   '-c:a','aac','-b:a','192k','-t',f'{project.duration:.6f}',
                   '-movflags','+faststart',output]
            _execute(cmd,None,cancel)
        else:
            shutil.copy2(joined, output)
        if progress:
            progress('Export complete',count,count)
    return output


"""Source matching and decode-size limits for Cazy Studio preview."""
import math

PREVIEW_QUALITIES=('Auto','720p','1080p','1440p','Native')
PROJECT_RESOLUTIONS=('1280 × 720','1920 × 1080','2560 × 1440','3840 × 2160',
                     '1080 × 1920','1440 × 2560','2160 × 3840')
ALLOWED_FORMATS={(1280,720),(1920,1080),(2560,1440),(3840,2160),
                 (1080,1920),(1440,2560),(2160,3840)}


def parse_resolution(text: str) -> tuple[int,int]:
    w,h=map(int,text.replace(' ','').split('×'))
    if (w,h) not in ALLOWED_FORMATS:raise ValueError('Unsupported resolution')
    return w,h


def source_project_format(width: int,height: int,fps: float) -> tuple[int,int,int]:
    if not isinstance(fps,(int,float)) or not math.isfinite(fps) or fps<=0:
        fps=60
    if (width,height) in ALLOWED_FORMATS:
        out=(width,height)
    else:
        # Respect aspect ratio; do not stretch cinematic/portrait sources.
        portrait=height>width
        candidates=[r for r in ALLOWED_FORMATS if (r[1]>r[0])==portrait]
        ratio=width/max(1,height)
        out=min(candidates,key=lambda r:(abs(math.log((r[0]/r[1])/ratio)),
                                         abs(math.log((r[0]*r[1])/max(1,width*height)))))
    rate=min((24,30,60,120,240),key=lambda v:abs(v-fps))
    return out[0],out[1],rate


def preview_processing_bounds(quality:str,widget_width:int,widget_height:int)->tuple[int,int]:
    if quality not in PREVIEW_QUALITIES:raise ValueError('Unsupported preview quality')
    if quality=='Auto':return max(160,widget_width),max(90,widget_height)
    if quality=='Native':return 7680,4320  # no intentional decode downscale
    long_edge={'720p':1280,'1080p':1920,'1440p':2560}[quality]
    return long_edge,long_edge  # preserve ratio; the monitor handles fit-to-window
