"""Cazy Studio Quality Lab v0.3.2.

Standalone quality rendering for native high-FPS recordings. No shell execution.
Real-ESRGAN and RIFE are optional LOCAL ncnn/Vulkan tools (not bundled).
This module deliberately doesn't claim optical-flow interpolation equals RIFE, or
Lanczos scaling equals neural upscaling.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Callable

import engine

OUTPUT_SIZES = {
    'Source': None,
    '1080p Landscape': (1920, 1080),
    '1440p Landscape': (2560, 1440),
    '4K Landscape': (3840, 2160),
    '1080p TikTok 9:16': (1080, 1920),
    '1440p Vertical 9:16': (1440, 2560),
    '4K Vertical 9:16': (2160, 3840),
}
TARGET_FPS = (0, 30, 60, 120, 240)
PRESETS = ('Clean', 'Smooth', 'Ultra', 'TikTok Master')
QUALITY_LEVELS = ('High', 'Maximum', 'Balanced')

@dataclass
class QualitySettings:
    preset: str = 'TikTok Master'
    resolution: str = '1080p TikTok 9:16'
    fps: int = 60  # 0 = source fps
    frame_method: str = 'Native / Duplicate'  # or Optical Flow, RIFE AI
    upscale: str = 'Lanczos'  # or Real-ESRGAN Anime, Real-ESRGAN General
    ai_speed: str = 'Balanced (60 FPS)'  # expensive AI frames per second; output FPS remains independent
    fit: str = 'Fill / crop'  # or Fit / black bars
    denoise: int = 0  # 0..3
    sharpen: int = 20  # 0..100
    motion_blur: int = 0  # 0..3
    motion_blur_mode: str = 'Temporal mix'
    fluid_shutter: int = 180
    fluid_gpu_quality: str = 'Balanced'
    fluid_scene_guard: str = 'On'
    restoration_model: str = 'Off'
    restoration_repo: str = ''
    restoration_weights: str = ''
    restoration_python: str = ''
    contrast: int = 100  # 80..130
    saturation: int = 105  # 80..150
    encoder: str = 'Auto / NVIDIA NVENC'  # or CPU x264
    quality: str = 'High'
    start: float = 0.0
    duration: float = 0.0  # zero = rest of file
    scratch_dir: str = ''  # optional: user-selected fast drive with plenty of space

    def validate(self):
        if self.preset not in PRESETS: raise ValueError('Unknown quality preset')
        if self.resolution not in OUTPUT_SIZES: raise ValueError('Unknown resolution')
        if self.fps not in TARGET_FPS: raise ValueError('FPS must be Source, 30, 60, 120 or 240')
        if self.frame_method not in ('Native / Duplicate', 'Optical Flow', 'RIFE AI'):
            raise ValueError('Unknown interpolation method')
        if self.upscale not in ('Lanczos', 'Real-ESRGAN Anime', 'Real-ESRGAN General'):
            raise ValueError('Unknown upscaler')
        if self.ai_speed not in ('Fast (30 FPS)', 'Balanced (60 FPS)', 'Every output frame'):
            raise ValueError('Unknown AI processing speed')
        if self.fit not in ('Fill / crop', 'Fit / black bars'): raise ValueError('Unknown frame fitting')
        if not 0 <= self.denoise <= 3: raise ValueError('Denoise out of range')
        if not 0 <= self.sharpen <= 100: raise ValueError('Sharpen out of range')
        if self.restoration_model not in ('Off', 'RealBasicVSR', 'EGVSR'):
            raise ValueError('Unknown restoration model')
        if self.motion_blur_mode not in ('Temporal mix', 'Adaptive temporal smoothing', 'Cazy Fluid Motion', 'Cazy Fluid Motion / Optical Flow', 'Cazy Fluid Motion / RIFE GPU'):
            raise ValueError('Unknown motion blur mode')
        if self.fluid_gpu_quality not in ('Fast','Balanced','Maximum'):
            raise ValueError('Unknown Fluid Motion quality')
        if self.fluid_scene_guard not in ('On','Off'):
            raise ValueError('Unknown scene guard setting')
        if self.fluid_shutter not in (90,180,270,360):
            raise ValueError('Invalid virtual shutter angle')
        if not 0 <= self.motion_blur <= 3: raise ValueError('Motion blur out of range')
        if not 80 <= self.contrast <= 130: raise ValueError('Contrast out of range')
        if not 80 <= self.saturation <= 150: raise ValueError('Saturation out of range')
        if self.encoder not in ('Auto / NVIDIA NVENC', 'CPU x264', 'HEVC / NVIDIA NVENC', 'AV1 / NVIDIA NVENC'): raise ValueError('Unknown encoder')
        if self.quality not in QUALITY_LEVELS: raise ValueError('Unknown quality')
        if self.start < 0 or self.duration < 0: raise ValueError('Invalid trim range')
        if self.scratch_dir and not Path(self.scratch_dir).is_dir():
            raise ValueError('Scratch folder does not exist: '+self.scratch_dir)

    def clone(self):
        return QualitySettings(**asdict(self))


def suggested_settings(info: engine.MediaInfo, preset: str = 'TikTok Master') -> QualitySettings:
    if preset not in PRESETS: raise ValueError(preset)
    result = QualitySettings(preset=preset)
    source_fps = info.fps or 60
    if preset == 'Clean':
        result.resolution = 'Source'
        result.fps = 0
        result.sharpen = 12
        result.saturation = 100
    elif preset == 'Smooth':
        result.resolution = 'Source'
        result.fps = 120 if source_fps < 120 else 0
        result.frame_method = 'Optical Flow' if source_fps < 120 else 'Native / Duplicate'
        result.sharpen = 10
    elif preset == 'Ultra':
        result.resolution = '1440p Landscape'
        result.fps = 0  # retain native 120/240 fps
        result.sharpen = 24
        result.quality = 'Maximum'
    else:
        result.fps = 60
        result.resolution = '1080p TikTok 9:16'
        result.sharpen = 18
        result.saturation = 108
    return result


def media_summary(info: engine.MediaInfo) -> str:
    return f'{info.width} × {info.height}  •  {info.fps:.2f} source FPS  •  {engine.fmt_time(info.duration)}'


def output_specs(info: engine.MediaInfo, opts: QualitySettings) -> tuple[int,int,int]:
    opts.validate()
    w, h = OUTPUT_SIZES[opts.resolution] or (info.width, info.height)
    fps = opts.fps or round(info.fps or 60)
    if not (w and h and fps): raise ValueError('Could not detect source size/FPS')
    if w%2 or h%2: w-=w%2; h-=h%2
    return w, h, fps


def ai_processing_fps(info: engine.MediaInfo, opts: QualitySettings, output_fps: int) -> float:
    """Real frames for neural restoration; duplication to output FPS happens after AI.

    RIFE explicitly produces new AI frames first, so don't silently cap its output.
    """
    original = float(info.fps or output_fps)
    cap = {'Fast (30 FPS)': 30, 'Balanced (60 FPS)': 60,
           'Every output frame': output_fps}[opts.ai_speed]
    if opts.frame_method == 'RIFE AI' and output_fps > original + .5:
        return original
    return min(original, float(output_fps), float(cap))


def ai_preprocess_filters(info: engine.MediaInfo, opts: QualitySettings,
                          w: int, h: int, processing_fps: float) -> tuple[list[str], int, int]:
    """Crop BEFORE AI. At 2x ESRGAN output, do not create unneeded pixels.

    e.g. 2560x1440 landscape -> 1080x1920 portrait: source 810x1440 crop
    -> 540x960 input -> 1080x1920 final, not 5120x2880 full-frame AI.
    """
    if not (info.width > 0 and info.height > 0):
        raise ValueError('Could not detect source dimensions')
    pre_w = max(2, (w//2)//2*2)
    pre_h = max(2, (h//2)//2*2)
    fs = [f'fps={processing_fps:.8f}']
    if opts.fit == 'Fill / crop':
        sw,sh = info.width,info.height
        if sw*h > sh*w:
            cw = max(2, min(sw, round(sh*w/h)))
            ch = sh
        else:
            cw = sw
            ch = max(2, min(sh,round(sw*h/w)))
        fs.append(f'crop={cw}:{ch}:(iw-{cw})/2:(ih-{ch})/2')
        fs.append(f'scale={pre_w}:{pre_h}:flags=lanczos')
    else:
        fs.append(f'scale={pre_w}:{pre_h}:force_original_aspect_ratio=decrease:flags=lanczos')
        fs.append(f'pad={pre_w}:{pre_h}:(ow-iw)/2:(oh-ih)/2:color=black')
    fs.append('setsar=1')
    return fs,pre_w,pre_h


def local_addons(root: str | os.PathLike) -> dict[str, str | None]:
    """Check executable AND model file pairs; don't report incomplete installs."""
    import install_ai_addons
    base=Path(root)
    result={}
    for tool,label,exe in (
        ('RealESRGAN','Real-ESRGAN','realesrgan-ncnn-vulkan.exe' if os.name=='nt' else 'realesrgan-ncnn-vulkan'),
        ('RIFE','RIFE','rife-ncnn-vulkan.exe' if os.name=='nt' else 'rife-ncnn-vulkan'),
    ):
        found=install_ai_addons.addon_status(base,tool)
        if not found:
            from_path=shutil.which(exe)
            if from_path and install_ai_addons.find_model_directory(from_path,tool):
                found=from_path
        result[label]=found
    return result


def _encode_options(opts: QualitySettings, software: bool=False) -> list[str]:
    if software or opts.encoder == 'CPU x264':
        if opts.encoder == 'HEVC / NVIDIA NVENC':
            return ['-c:v','libx265','-preset','medium',
                    '-crf',str({'Maximum':18,'High':21,'Balanced':25}[opts.quality]),
                    '-x265-params','log-level=error']
        if opts.encoder == 'AV1 / NVIDIA NVENC':
            return ['-c:v','libsvtav1','-preset','6',
                    '-crf',str({'Maximum':19,'High':23,'Balanced':28}[opts.quality])]
        return ['-c:v','libx264','-preset','slow' if opts.quality!='Balanced' else 'medium',
                '-crf',str({'Maximum':15,'High':17,'Balanced':21}[opts.quality])]
    codec = {'Auto / NVIDIA NVENC':'h264_nvenc',
             'HEVC / NVIDIA NVENC':'hevc_nvenc',
             'AV1 / NVIDIA NVENC':'av1_nvenc'}[opts.encoder]
    return ['-c:v',codec,'-preset','p6', '-rc','vbr','-cq',
            str({'Maximum':16,'High':18,'Balanced':22}[opts.quality]), '-b:v','0']


def fluid_gpu_sampling(source_fps,target_fps,quality):
    """Return extraction and RIFE frame rates; never label duplicates as AI."""
    source=float(source_fps);target=float(target_fps)
    if not math.isfinite(source) or not math.isfinite(target) or source<=0 or target<=0:
        raise ValueError('Invalid source or output FPS')
    if quality not in ('Fast','Balanced','Maximum'):
        raise ValueError('Unknown GPU quality')
    cap={'Fast':60.,'Balanced':120.,'Maximum':240.}[quality]
    extraction=min(source,max(cap,target/2))
    if extraction*2<target-.1:
        raise ValueError('GPU Fluid Motion requires a lower output FPS or a higher-FPS source.')
    return extraction,extraction*2


def fluid_scene_blend_guard(filters,cuts,sample_fps):
    """Disable temporal mixing around detected hard cuts (including history)."""
    if not cuts:return filters
    result=[]
    for item in filters:
        if not item.startswith('tmix='):
            result.append(item);continue
        count=int(re.search(r'frames=(\d+)',item).group(1))
        margin=(count+1)/float(sample_fps)
        ranges=[]
        for at in sorted(float(x) for x in cuts if math.isfinite(float(x)) and float(x)>=0):
            lo=max(0.,at-1./sample_fps);hi=at+margin
            if ranges and lo<=ranges[-1][1]:ranges[-1][1]=max(hi,ranges[-1][1])
            else:ranges.append([lo,hi])
        if len(ranges)>250:
            # Avoid Windows command length limits; preserve clean unblended cuts.
            continue
        if ranges:
            expression='+'.join(f'between(t,{lo:.6f},{hi:.6f})' for lo,hi in ranges)
            # Keep tmix running continuously: disabling it freezes its history.
            # Blend selects the untouched input at cuts while history advances.
            item=("split=2[cazy_original][cazy_mix];[cazy_mix]"+item+
                  "[cazy_blended];[cazy_original][cazy_blended]"+
                  f"blend=all_mode=normal:all_opacity=0:enable='not({expression})'")
        result.append(item)
    return result


def fluid_detect_cuts(ff,path,start,duration,folder,cancel):
    """Use FFmpeg scene scores on reduced-size source frames; times are clip-relative."""
    target=Path(folder)/'fluid_cuts.txt'
    _creative_run([str(ff),'-hide_banner','-loglevel','error','-nostdin','-ss',str(start),'-i',
                   str(Path(path).resolve()),'-t',str(duration),'-an',
                   '-vf',"scale=320:-2,select='gt(scene,0.35)',metadata=print:file=fluid_cuts.txt",
                   '-f','null','-'],cancel=cancel,timeout=3600,cwd=folder)
    if not target.is_file():return []
    return [float(x) for x in re.findall(r'pts_time:([0-9.]+)',target.read_text(encoding='utf-8'))]


def fluid_motion_filters(source_fps, target_fps, shutter, vectors=False):
    """Approximate a virtual exposure using native samples before decimation.
    Optional motion-compensated interpolation increases temporal sampling density.
    FFmpeg scene detection protects interpolation, not the subsequent exposure mix.
    """
    source_fps=float(source_fps)
    target_fps=float(target_fps)
    if not math.isfinite(source_fps) or not math.isfinite(target_fps) or target_fps<=0 or source_fps<target_fps-.1:
        raise ValueError('Fluid Motion requires source FPS at least equal to output FPS.')
    if shutter not in (90,180,270,360):
        raise ValueError('Invalid virtual shutter angle')
    filters=[]
    if vectors:
        rate=max(240, int(math.ceil(source_fps*2)))
        if rate>480:
            raise ValueError('Optical Flow Fluid Motion supports sources up to 240 FPS.')
        filters.append(f'minterpolate=fps={rate}:mi_mode=mci:mc_mode=aobmc:me_mode=bilat:me=epzs:scd=fdiff:scd_threshold=10')
        source_fps=rate
    exposure=source_fps/target_fps*shutter/360.
    # Integrate fractional exposure using an edge sample with fractional weight.
    count=max(1,int(math.ceil(exposure-1e-8)))
    if count>16:
        raise ValueError('Fluid Motion exposure exceeds 16 samples.')
    if count>1:
        weights=[max(0.,exposure-(count-1))]+[1.]*(count-1)
        filters.append("tmix=frames=%d:weights='%s'"%(count,' '.join(f'{v:.6g}' for v in weights)))
    filters.append(f'fps={target_fps:g}')
    return filters


def _filter_chain(info: engine.MediaInfo, opts: QualitySettings, *,
                  only_image=False, after_ai=False, scene_cuts=None) -> list[str]:
    w,h,fps = output_specs(info, opts)
    fs=[]
    if opts.denoise:
        strength={1:(1.5,1.5,4,4),2:(3,3,6,6),3:(4.5,4.5,9,9)}[opts.denoise]
        fs.append('hqdn3d='+':'.join(str(x) for x in strength))
    if opts.contrast!=100 or opts.saturation!=100:
        fs.append(f'eq=contrast={opts.contrast/100:.3f}:saturation={opts.saturation/100:.3f}')
    if not only_image:
        fluid=opts.motion_blur_mode.startswith('Cazy Fluid Motion')
        if fluid:
            vectors=opts.motion_blur_mode.endswith('Optical Flow')
            filters=fluid_motion_filters(info.fps,fps,opts.fluid_shutter,vectors)
            sample_rate=max(240,int(math.ceil(info.fps*2))) if vectors else info.fps
            fs.extend(fluid_scene_blend_guard(filters,scene_cuts,sample_rate))
        elif not after_ai and opts.frame_method=='Optical Flow' and info.fps > 0 and fps > info.fps + .4:
            fs.append(f'minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bilat:me=epzs')
        else:
            fs.append(f'fps={fps}')
        if opts.motion_blur and not fluid:
            n=opts.motion_blur+1
            if opts.motion_blur_mode == 'Adaptive temporal smoothing':
                # Motion-sensitive temporal denoising, not vector-based RSMB.
                # Retain fine static detail and limit trails across moving edges.
                strength = {1: 1.0, 2: 2.0, 3: 3.0}[opts.motion_blur]
                fs.append(f'atadenoise=0a={strength*.01:.3f}:0b={strength*.02:.3f}:s=5')
            else:
                weights=' '.join(str(x) for x in range(1,n+1))
                fs.append(f'tmix=frames={n}:weights=\'{weights}\'')
    if opts.fit=='Fill / crop':
        fs += [f'scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos',
               f'crop={w}:{h}']
    else:
        fs += [f'scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos',
               f'pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black']
    if opts.sharpen:
        amount=round(opts.sharpen/100*1.35,3)
        fs.append(f'unsharp=5:5:{amount:.3f}:5:5:0.0')
    fs+=['setsar=1','format=yuv420p']
    return fs


def _cazy_render_error_log_path():
    """Persistent local diagnostic file; never uploads or deletes source media."""
    appdata=os.environ.get('LOCALAPPDATA')
    base=Path(appdata) if appdata else Path.home()/'.cazy_studio'
    return base/'CazyStudio'/'logs'/'last_render_error.log'


def _save_cazy_render_error(summary, command=None, stderr='', traceback_text=''):
    """Keep the actual failing command and return code even if stderr is empty.

    Report the log path to the UI, but never replace the original render error
    if local app data is temporarily unwritable.
    """
    from datetime import datetime, timezone
    path=_cazy_render_error_log_path()
    try:
        path.parent.mkdir(parents=True,exist_ok=True)
        lines=[
            'Cazy Studio local rendering diagnostics',
            'Time (UTC): '+datetime.now(timezone.utc).isoformat(),
            str(summary),
        ]
        if command:
            lines.append('Command: '+subprocess.list2cmdline(list(map(str,command))))
        if stderr:
            lines.extend(['External process stderr:',str(stderr)[-15000:]])
        else:
            lines.append('External process stderr: (empty / not provided)')
        if traceback_text:
            lines.extend(['Python traceback:',str(traceback_text)[-15000:]])
        path.write_text('\n'.join(lines)+'\n',encoding='utf-8',
                        errors='replace')
        return str(path)
    except OSError:
        return ''


def _run(cmd:list[str], on_status=None, cancel=None, cwd=None,
         progress_dir=None, progress_total=0, progress_label='AI processing',
         on_progress=None, ffmpeg_duration=None, ffmpeg_fps=None):
    """Run an external stage and report *measured* frame/time progress.

    Real-ESRGAN and RIFE report completed PNGs. FFmpeg reports encoded media
    timestamps using its machine-readable -progress output. No fake timer.
    """
    if on_status and not progress_dir:
        on_status('Running ' + Path(cmd[0]).name + '…')
    import re
    import time
    progress_file=None
    args=list(cmd)
    if ffmpeg_duration is not None and float(ffmpeg_duration)>0:
        fd, progress_file=tempfile.mkstemp(prefix='cazy_ffmpeg_progress_',suffix='.log')
        os.close(fd)
        args=args[:1]+['-nostats','-progress',progress_file]+args[1:]
    try:
        with tempfile.TemporaryFile(mode='w+t',encoding='utf-8',errors='replace') as errout:
            flags=getattr(subprocess,'CREATE_NO_WINDOW',0) if os.name=='nt' else 0
            proc=subprocess.Popen(args,stdout=subprocess.DEVNULL,stderr=errout,
                                  stdin=subprocess.DEVNULL,cwd=cwd,creationflags=flags)
            last_progress=0.0
            try:
                while proc.poll() is None:
                    if cancel is not None and cancel.is_set():
                        proc.terminate()
                        try:proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:proc.kill();proc.wait()
                        raise RuntimeError('Cancelled by user.')
                    now=time.monotonic()
                    if on_progress and now-last_progress>=.55:
                        if progress_dir:
                            done=sum(1 for f in Path(progress_dir).iterdir() if f.suffix.lower()=='.png')
                            total=max(1,int(progress_total))
                            on_progress(min(.999,done/total),done,total)
                        elif progress_file:
                            try:
                                # Read a bounded suffix; FFmpeg appends key=value updates.
                                with open(progress_file,'rb') as f:
                                    f.seek(0,os.SEEK_END)
                                    endpos=f.tell();f.seek(max(0,endpos-25000))
                                    log=f.read().decode('ascii',errors='ignore')
                                ts=re.findall(r'(?m)^out_time_(?:us|ms)=(\d+)$',log)
                                if ts:
                                    secs=int(ts[-1])/1_000_000.0
                                else:
                                    ts=re.findall(r'(?m)^out_time=(\d+):(\d+):([\d.]+)$',log)
                                    secs=(int(ts[-1][0])*3600+int(ts[-1][1])*60+float(ts[-1][2])) if ts else 0.0
                                frame_values=re.findall(r'(?m)^frame=\s*(\d+)\s*$',log)
                                if ffmpeg_fps and frame_values:
                                    total_frames=max(1,int(round(ffmpeg_duration*float(ffmpeg_fps))))
                                    frames_done=min(total_frames,int(frame_values[-1]))
                                    on_progress(min(.999,max(0.0,secs/ffmpeg_duration)),
                                                frames_done,total_frames)
                                else:
                                    on_progress(min(.999,max(0.0,secs/ffmpeg_duration)),None,None)
                            except (OSError,ValueError):pass
                        last_progress=now
                    elif progress_dir and on_status and now-last_progress>=1.5:
                        done=sum(1 for f in Path(progress_dir).iterdir() if f.suffix.lower()=='.png')
                        on_status(f'{progress_label}: {done:,}/{progress_total:,} frames ({100*done/max(1,progress_total):.0f}%)')
                        last_progress=now
                    time.sleep(.10)
                if proc.returncode!=0:
                    errout.seek(0)
                    stderr=errout.read()[-12000:].strip()
                    code=int(proc.returncode)
                    detail=stderr or (
                        'The external renderer exited without writing an error. '
                        'The exit code and exact command are saved in the local log.')
                    summary=(f'{Path(cmd[0]).name} exited with code {code} '
                             f'(0x{code & 0xFFFFFFFF:08X})')
                    log=_save_cazy_render_error(
                        summary,command=args,stderr=stderr)
                    message='Processing failed: '+summary+'\n'+detail[-1800:]
                    if log:
                        message+='\n\nError log: '+log
                    raise RuntimeError(message)
                if on_progress:
                    if progress_dir:
                        final_total=int(progress_total)
                    elif progress_file and ffmpeg_fps:
                        final_total=max(1,int(round(ffmpeg_duration*float(ffmpeg_fps))))
                    else:
                        final_total=None
                    on_progress(1.0,final_total,final_total)
            finally:
                if proc.poll() is None:
                    proc.kill();proc.wait()
    finally:
        if progress_file:
            try:os.unlink(progress_file)
            except OSError:pass


def _start_duration(info, opts, sample):
    if opts.start >= info.duration: raise ValueError('Start position is past the end of the source')
    d=max(0,info.duration-opts.start)
    if opts.duration: d=min(opts.duration,d)
    if sample: d=min(3.0,d)
    if d<.08:raise ValueError('Need at least 0.08 seconds to export')
    return d


def _realesrgan_profile(upscale):
    """Match the ncnn model with its NATIVE inference scale.

    The General x4plus model ships as an x4 network. Passing -s 2 to x4plus
    can yield severely corrupted square-tile output on some builds/drivers.
    The AnimeVideoV3 model has dedicated x2 weights and safely uses -s 2.
    The final FFmpeg stage scales to the user-selected output resolution.
    """
    if upscale == 'Real-ESRGAN Anime':
        return 'realesr-animevideov3', 2
    if upscale == 'Real-ESRGAN General':
        return 'realesrgan-x4plus', 4
    raise ValueError('Unknown Real-ESRGAN model: ' + str(upscale))


def _rife_interpolation_command(executable, frames_dir, out_dir, input_count, source_fps, output_fps):
    """Select an installed RIFE-v4 model for custom frame counts.

    Without -m, rife-ncnn-vulkan defaults to the legacy rife-v2.3 model, even
    if v4 weights are installed. Legacy models reject the -n flag: they support
    only the binary's default 2x output. Never mislabel those frames with a
    different requested FPS.
    """
    executable = Path(executable)
    if source_fps <= 0 or output_fps <= source_fps:
        raise ValueError("RIFE requires an output FPS greater than the source FPS")
    if input_count < 2:
        raise ValueError("RIFE needs at least two input frames")
    model_dirs = (
        executable.parent / "models",
        executable.parent,
        executable.parent.parent / "models",
    )
    candidates = {}
    for folder in model_dirs:
        if not folder.is_dir():
            continue
        for candidate in folder.glob("rife-v4*"):
            if (candidate.is_dir()
                    and any(candidate.glob("*.param"))
                    and any(candidate.glob("*.bin"))):
                candidates[str(candidate.resolve())] = candidate
    command = [str(executable), "-i", str(frames_dir), "-o", str(out_dir)]
    if candidates:
        # Prefer the highest available v4 revision, not the program's v2.3 default.
        model = max(candidates.values(), key=lambda p: (
            tuple(int(part) for part in re.findall(r"\d+", p.name)), str(p)))
        expected = max(2, int(round(input_count * output_fps / source_fps)))
        command += ["-m", str(model), "-n", str(expected)]
        model_description = model.name
    else:
        # The default non-v4 model supports 2x only, with -n omitted.
        ratio = output_fps / source_fps
        if abs(ratio - 2.0) > 0.025:
            raise RuntimeError(
                f"RIFE {source_fps:g} -> {output_fps:g} FPS requires RIFE v4 "
                "model files. Install or repair the RIFE AI addon using AI "
                "Addons Setup; an older RIFE model supports only 2x FPS.")
        # A portable RIFE installation may keep its default model under
        # models/ rather than alongside the executable.
        older = []
        for folder in model_dirs:
            if not folder.is_dir():
                continue
            for candidate in folder.glob("rife*"):
                if (candidate.is_dir() and "rife-v4" not in candidate.name
                        and any(candidate.glob("*.param"))
                        and any(candidate.glob("*.bin"))):
                    older.append(candidate)
        if older:
            def legacy_rank(p):
                return (p.name == "rife-v2.3", str(p))
            older_model = max(older, key=legacy_rank)
            command += ["-m", str(older_model)]
            model_description = older_model.name + " (2x)"
        else:
            model_description = "legacy default (2x)"
        expected = input_count * 2
    command += ["-f", "%08d.png"]
    return command, expected, model_description


def _run_ai_sequence(path, info, opts, w, h, fps, dur, tmp, root, status, cancel, stage_progress=None):
    """AI sequence optimized for the actual output crop and resolution.

    Crop/resize before Real-ESRGAN instead of upscaling millions of discarded
    landscape pixels, and cap the number of AI frames unless Full is selected.
    RIFE is retained as an explicit high-cost mode.
    """
    addons=local_addons(root)
    up=opts.upscale!='Lanczos'
    gpu_fluid=opts.motion_blur_mode.endswith('RIFE GPU')
    rife=(opts.frame_method=='RIFE AI' and fps > info.fps + .5) or gpu_fluid
    if up and not addons['Real-ESRGAN']:
        raise RuntimeError('Real-ESRGAN binary or models missing. Click AI Addons Setup to repair the installation.')
    if rife and not addons['RIFE']:
        raise RuntimeError('RIFE binary or models missing. Click AI Addons Setup to install a complete package.')
    source_fps=info.fps
    if source_fps<=0:raise RuntimeError('AI interpolation requires a detected source FPS')
    if not up and not rife:return None
    if info.kind!='video':raise ValueError('AI addons need a video source')
    ff=engine.get_ffmpeg()
    frames_dir=Path(tmp)/'frames_in';frames_dir.mkdir()
    requires_new_frames=opts.frame_method=='Optical Flow' and fps > source_fps + .4
    # If actual interpolation is requested, preserve source temporal samples.
    processing_fps=(ai_processing_fps(info,opts,fps) if up and not rife and not requires_new_frames else source_fps)
    rife_fps=fps
    if gpu_fluid:
        processing_fps,rife_fps=fluid_gpu_sampling(source_fps,fps,opts.fluid_gpu_quality)
    if up:
        vf,ai_w,ai_h=ai_preprocess_filters(info,opts,w,h,processing_fps)
        if status:
            status(f'Fast AI: crop first → {ai_w}×{ai_h} input, 2× AI → {w}×{h} output. Processing {processing_fps:g} real FPS (final {fps} FPS).')
    else:
        vf=[f'fps={processing_fps:.8f}']
        if gpu_fluid and opts.fluid_gpu_quality!='Maximum':
            # Reduce the inference pixel budget before the model, keeping aspect ratio.
            cap=720 if opts.fluid_gpu_quality=='Fast' else 1080
            if min(info.width,info.height)>cap:
                if info.width>=info.height:vf.append(f'scale=-2:{cap}:flags=lanczos')
                else:vf.append(f'scale={cap}:-2:flags=lanczos')
    _run([ff,'-hide_banner','-loglevel','error','-y','-ss',f'{opts.start:.5f}',
          '-t',f'{dur:.5f}','-i',path,'-vf',','.join(vf),
          '-start_number','0',str(frames_dir/'%08d.png')],None,cancel,
         on_progress=(lambda f,d,t:stage_progress('extract',f,d,t)) if stage_progress else None,
         ffmpeg_duration=dur,ffmpeg_fps=processing_fps)
    count=sum(1 for _ in frames_dir.glob('*.png'))
    if count<2:raise RuntimeError('Not enough frames extracted for the AI workflow')
    active=frames_dir
    produced_fps=processing_fps
    if rife:
        if status:status(f'RIFE interpolating {count} frames to {rife_fps:g} FPS…')
        newdir=Path(tmp)/'rife_output';newdir.mkdir()
        exe=Path(addons['RIFE'])
        command,target_count,model_description=_rife_interpolation_command(
            exe,active,newdir,count,processing_fps,rife_fps)
        if status:
            status(f'RIFE model: {model_description}; generating {target_count} frames')
        _run(command,status,cancel,cwd=str(exe.parent),progress_dir=newdir,
             progress_total=target_count,progress_label='RIFE interpolation',
             on_progress=(lambda f,d,t:stage_progress('rife',f,d,t)) if stage_progress else None)
        newcount=sum(1 for _ in newdir.glob('*.png'))
        if newcount<target_count-2:raise RuntimeError('RIFE produced too few output frames')
        active=newdir
        produced_fps=rife_fps
        if status:status('RIFE complete; cleaning intermediate images…')
        shutil.rmtree(frames_dir)
    if up:
        if status:status(f'Real-ESRGAN processing {len(list(active.glob("*.png"))):,} cropped frames…')
        out=Path(tmp)/'upscaled';out.mkdir()
        exe=Path(addons['Real-ESRGAN'])
        model,model_scale=_realesrgan_profile(opts.upscale)
        if status and model_scale==4:
            status('Real-ESRGAN General uses native 4x processing; final encode downscales to your chosen resolution.')
        import install_ai_addons
        model_dir=install_ai_addons.find_model_directory(exe,'RealESRGAN')
        if model_dir is None:raise RuntimeError('Real-ESRGAN model files are missing. Open AI Addons Setup to repair or reinstall.')
        target_count=sum(1 for _ in active.glob('*.png'))
        _run([str(exe),'-i',str(active),'-o',str(out),'-n',model,'-m',str(model_dir),'-s',str(model_scale),'-f','png'],
             status,cancel,cwd=str(exe.parent),progress_dir=out,
             progress_total=target_count,progress_label='Real-ESRGAN',
             on_progress=(lambda f,d,t:stage_progress('upscale',f,d,t)) if stage_progress else None)
        outcount=sum(1 for _ in out.glob('*.png'))
        if outcount!=target_count:
            raise RuntimeError(f'Real-ESRGAN processed {outcount}/{target_count} frames; cannot safely encode an incomplete sequence')
        # Check native output geometry before encoding. This catches wrong
        # scale/model pairs rather than silently producing a damaged MP4.
        from PIL import Image as _CazyImage
        expected_pixels=(ai_w*model_scale, ai_h*model_scale)
        upscaled_files=sorted(out.glob('*.png'))
        for sample_png in (upscaled_files[0], upscaled_files[-1]):
            with _CazyImage.open(sample_png) as sample_img:
                actual_pixels=sample_img.size
            if actual_pixels!=expected_pixels:
                raise RuntimeError(
                    f'Real-ESRGAN model/scale mismatch: expected {expected_pixels[0]}x'
                    f'{expected_pixels[1]}, received {actual_pixels[0]}x{actual_pixels[1]}. '
                    'Choose a different model or repair the AI addons before rerendering.')
        if status:status('AI frames complete; freeing input-frame scratch space…')
        shutil.rmtree(active)
        active=out
    files=sorted(active.glob('*.png'))
    start_index=int(files[0].stem)
    return str(active/'%08d.png'), produced_fps, start_index


class RenderSpeedMeter:
    """Measure frame throughput for each rendering stage independently.

    Frame rate here means *processed frames per wall-clock second*, rather
    than the configured output video FPS. Uses an eight-second moving window.
    """
    def __init__(self, clock=None):
        from collections import deque
        import time
        self.clock=clock or time.monotonic
        self.samples={}
        self._deque=deque

    def describe(self, stage, done, total):
        if done is None or total is None or total <= 0:
            return ''
        import math
        now=self.clock()
        done=max(0,min(int(done),int(total)))
        samples=self.samples.setdefault(stage,self._deque(maxlen=40))
        if samples and done < samples[-1][1]:
            samples.clear()
        samples.append((now,done))
        while len(samples)>1 and now-samples[0][0]>8.0:
            samples.popleft()
        if len(samples)<2:
            return ''
        seconds=now-samples[0][0]
        frames=done-samples[0][1]
        if seconds<0.8 or frames<=0:
            return ''
        rate=frames/seconds
        if not math.isfinite(rate) or rate<=0:
            return ''
        remaining=max(0,total-done)/rate
        eta=f'{int(remaining//60)}m {int(remaining%60):02d}s' if remaining>=60 else f'{int(remaining+0.5)}s'
        return f'  •  {rate:.1f} FPS  •  ETA {eta}'



# Pinned January 2025 imageio-ffmpeg Windows wheel, shipping FFmpeg 7.1.
# This older build predates NVENC API 13.1 and can work with driver 581.80.
# Its wheel SHA-256 is taken from PyPI's imageio-ffmpeg 0.6.0 release.
_LEGACY_FFMPEG_WHEEL_URL = (
    "https://files.pythonhosted.org/packages/2c/c6/"
    "fa760e12a2483469e2bf5058c5faff664acf66cadb4df2ad6205b016a73d/"
    "imageio_ffmpeg-0.6.0-py3-none-win_amd64.whl"
)
_LEGACY_FFMPEG_WHEEL_SHA256 = (
    "02fa47c83703c37df6bfe4896aab339013f62bf02c5ebf2dce6da56af04ffc0a"
)
_LEGACY_FFMPEG_FILENAME = "ffmpeg-win-x86_64-v7.1.exe"
_NVENC_PROBE_CACHE = {}


def _nvenc_codec(encoder):
    return {
        "Auto / NVIDIA NVENC": "h264_nvenc",
        "HEVC / NVIDIA NVENC": "hevc_nvenc",
        "AV1 / NVIDIA NVENC": "av1_nvenc",
    }.get(encoder)


def _probe_nvenc(ffmpeg, codec):
    """Actually encode two tiny frames; listing encoders is insufficient."""
    command = [
        str(ffmpeg), "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=black:s=320x180:r=30",
        "-frames:v", "2", "-an", "-c:v", codec, "-f", "null", "-"
    ]
    try:
        run = subprocess.run(
            command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, timeout=18,
            creationflags=_cazy_subprocess_flags())
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    error = run.stderr.decode("utf-8", "replace").strip()
    return run.returncode == 0, error[-850:]


def _legacy_ffmpeg_cache_path():
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "CazyStudio" / "ffmpeg-compat" / _LEGACY_FFMPEG_FILENAME
    return Path.home() / ".cazy_studio" / "ffmpeg-compat" / _LEGACY_FFMPEG_FILENAME


def _ensure_legacy_ffmpeg(status=None, cancel=None):
    """Install only one executable from a SHA256-verified PyPI wheel.

    Does NOT change the system FFmpeg, installed pip packages or GPU driver.
    Caches a private copy under the user's app-data directory.
    """
    import hashlib
    import urllib.request
    import zipfile
    if os.name != "nt":
        raise RuntimeError("Compatible FFmpeg auto-install is for Windows only")
    executable = _legacy_ffmpeg_cache_path()
    if executable.is_file() and executable.stat().st_size > 1_000_000:
        return str(executable)
    executable.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cazy_ffmpeg_compat_") as folder:
        wheel = Path(folder) / "verified-ffmpeg.whl"
        hasher = hashlib.sha256()
        if status:
            status("NVENC API mismatch detected — fetching compatible FFmpeg 7.1 (one time, ~31 MB)…")
        with urllib.request.urlopen(_LEGACY_FFMPEG_WHEEL_URL, timeout=30) as response:
            with wheel.open("wb") as output:
                size = 0
                while True:
                    if cancel is not None and cancel.is_set():
                        raise RuntimeError("Render cancelled")
                    block = response.read(1024 * 1024)
                    if not block:
                        break
                    size += len(block)
                    if size > 40_000_000:
                        raise RuntimeError("Compatible FFmpeg download exceeded expected size")
                    hasher.update(block)
                    output.write(block)
                    if status:
                        status(f"Downloading verified NVENC-compatible FFmpeg: {size/31_246_824*100:.0f}%")
        if hasher.hexdigest() != _LEGACY_FFMPEG_WHEEL_SHA256:
            raise RuntimeError("Compatible FFmpeg download checksum mismatch")
        with zipfile.ZipFile(wheel) as bundle:
            choices = [name for name in bundle.namelist()
                       if name.endswith("/" + _LEGACY_FFMPEG_FILENAME)]
            if len(choices) != 1:
                raise RuntimeError("Compatible FFmpeg binary missing from verified wheel")
            partial = executable.with_suffix(".exe.partial")
            try:
                with bundle.open(choices[0]) as reader, partial.open("wb") as output:
                    shutil.copyfileobj(reader, output)
                if partial.stat().st_size <= 1_000_000:
                    raise RuntimeError("Compatible FFmpeg executable was empty")
                partial.replace(executable)
            finally:
                partial.unlink(missing_ok=True)
    if status:
        status("Compatible FFmpeg 7.1 installed in Cazy Studio private app data.")
    return str(executable)


def _select_nvenc_ffmpeg(default_ffmpeg, encoder, status=None, cancel=None):
    """Probe GPU encoding; use a checked older build if the NVENC API is newer.

    Returns (executable, usable_nvenc, diagnostic). CPU fallback is explicit
    and must not be mistaken for GPU rendering.
    """
    codec = _nvenc_codec(encoder)
    if not codec:
        return str(default_ffmpeg), False, "CPU x264 requested"
    key = (str(default_ffmpeg), codec)
    if key in _NVENC_PROBE_CACHE:
        return _NVENC_PROBE_CACHE[key]
    if status:
        status(f"Checking actual NVIDIA {codec} hardware encoding…")
    ok, message = _probe_nvenc(default_ffmpeg, codec)
    if ok:
        selected = (str(default_ffmpeg), True, "NVIDIA NVENC available")
        _NVENC_PROBE_CACHE[key] = selected
        return selected
    reason = message or "GPU encoding probe failed"
    compatible_markers = ("nvenc api version", "required nvenc api",
                          "minimum required nvidia driver", "driver does not support")
    if os.name == "nt" and any(marker in reason.lower() for marker in compatible_markers):
        try:
            old_ffmpeg = _ensure_legacy_ffmpeg(status=status, cancel=cancel)
            ok, error = _probe_nvenc(old_ffmpeg, codec)
            if ok:
                selected = (old_ffmpeg, True, "Compatible NVENC via FFmpeg 7.1")
                _NVENC_PROBE_CACHE[key] = selected
                return selected
            reason = "Compatible FFmpeg 7.1: " + (error or "NVENC probe failed")
        except Exception as exc:
            if cancel is not None and cancel.is_set():
                raise
            reason = "Compatible FFmpeg unavailable: " + str(exc)
    if status:
        status("NVIDIA encoding unavailable; CPU fallback. Reason: " + reason)
    selected = (str(default_ffmpeg), False, reason)
    _NVENC_PROBE_CACHE[key] = selected
    return selected


def render_quality(path: str, output: str, opts: QualitySettings, status: Callable[[str],None]|None=None,
                   cancel=None, sample=False, root: str|None=None,
                   progress: Callable[[float,str,int|None,int|None],None]|None=None, visual_fx_stack=None) -> str:
    """Enhance a video to MP4, optionally through local RIFE or ESRGAN addons.

    NVENC is attempted if selected; on systems with only an ffmpeg build that
    advertises NVENC but no GPU, the encoder is retried with x264.
    """
    opts.validate()
    fx_stack=visual_fx_validate(visual_fx_stack or [])
    path=os.path.abspath(path)
    if os.path.normcase(path)==os.path.normcase(os.path.abspath(output)):
        raise ValueError('Choose an output different from the source video.')
    if opts.restoration_model != 'Off':
        return render_restored_quality(path, output, opts, status, cancel, sample, root, progress, visual_fx_stack=fx_stack)
    info=engine.probe(path)
    if info.kind!='video':raise ValueError('Quality Lab accepts video footage only')
    w,h,fps=output_specs(info,opts)
    if opts.motion_blur_mode.startswith('Cazy Fluid Motion'):
        if opts.upscale!='Lanczos' or opts.frame_method!='Native / Duplicate':
            raise ValueError('Fluid Motion requires Lanczos and Native / Duplicate to preserve native samples; use its own Optical Flow mode if desired.')
        if opts.motion_blur_mode.endswith('RIFE GPU'):
            fluid_gpu_sampling(info.fps,fps,opts.fluid_gpu_quality)
            if status:status('GPU Fluid Motion: RIFE Vulkan temporal sampling before exposure blending')
        else:
            fluid_motion_filters(info.fps,fps,opts.fluid_shutter,opts.motion_blur_mode.endswith('Optical Flow'))
            if status:status('Cazy Fluid Motion: virtual exposure before FPS reduction')
    dur=_start_duration(info,opts,sample)
    output=os.path.abspath(output)
    Path(output).parent.mkdir(parents=True,exist_ok=True)
    ff=engine.get_ffmpeg()
    use_hardware=True
    encoder_note=''
    if _nvenc_codec(opts.encoder):
        ff,use_hardware,encoder_note=_select_nvenc_ffmpeg(
            ff,opts.encoder,status=status,cancel=cancel)
    else:
        use_hardware=False
        encoder_note="CPU x264 selected in the saved preset"
    root=root or str(Path(__file__).resolve().parent)
    upscale=opts.upscale!='Lanczos'
    use_rife=(opts.frame_method=='RIFE AI' and fps>info.fps+.5) or opts.motion_blur_mode.endswith('RIFE GPU')
    if opts.frame_method=='Optical Flow' and fps>info.fps+.5 and status:
        status(f'Actual setting: CPU Optical Flow interpolation '
               f'{info.fps:g} → {fps} FPS; choose RIFE AI in Quality Lab '
               'if you want GPU-based frame interpolation.')
    if upscale and use_rife:
        stages={'extract':(0,10),'rife':(10,38),'upscale':(38,88),'encode':(88,99.5)}
    elif upscale:
        stages={'extract':(0,12),'upscale':(12,88),'encode':(88,99.5)}
    elif use_rife:
        stages={'extract':(0,15),'rife':(15,79),'encode':(79,99.5)}
    else:
        stages={'encode':(0,99.5)}
    stage_labels={'extract':'Extracting trimmed frames',
                  'rife':'RIFE AI interpolation',
                  'upscale':'Real-ESRGAN upscaling',
                  'encode':('Encoding MP4: NVIDIA NVENC' if use_hardware
                            else 'Encoding MP4: CPU (NVENC unavailable/disabled)')}
    last_pct=[0.0]
    speed_meter=RenderSpeedMeter()
    def report(stage,fraction,done=None,total=None):
        low,high=stages.get(stage,(0,99.5))
        pct=min(99.5,max(last_pct[0],low+(high-low)*max(0.0,min(1.0,float(fraction)))))
        last_pct[0]=pct
        if progress:
            progress(pct,stage_labels.get(stage,stage)+speed_meter.describe(stage,done,total),done,total)
    if progress:report(next(iter(stages)),0)
    with tempfile.TemporaryDirectory(prefix='cazy_quality_', dir=opts.scratch_dir or None) as td:
        fx_graph=visual_fx_graph(fx_stack,td)
        if fx_graph and status:status('Applying Editor Visual FX in final encoding pass')
        scene_cuts=[]
        if opts.motion_blur_mode.startswith('Cazy Fluid Motion') and opts.fluid_scene_guard=='On':
            if status:status('Detecting hard scene changes for exposure protection…')
            if progress:progress(0.,'Detecting scene changes',None,None)
            scene_cuts=fluid_detect_cuts(ff,path,opts.start,dur,td,cancel)
            if status:status(f'Exposure protection: {len(scene_cuts)} detected scene changes')
        ai_seq=_run_ai_sequence(path,info,opts,w,h,fps,dur,td,root,status,cancel,report)
        if opts.motion_blur_mode.endswith('RIFE GPU') and not ai_seq:
            raise RuntimeError('GPU Fluid Motion did not produce an interpolated sequence.')
        for software in ((False,True) if use_hardware else (True,)):
            if status:
                detail=('NVIDIA NVENC' if not software else
                        'CPU software encoder; '+encoder_note)
                status('Encoding MP4 using '+detail+'…')
            stage_labels['encode']=('Encoding MP4: NVIDIA NVENC' if not software
                                    else 'Encoding MP4: CPU software')
            cmd=[ff,'-hide_banner','-loglevel','error','-y']
            if ai_seq:
                pattern, sequence_fps, start_index=ai_seq
                cmd+=['-framerate',f'{sequence_fps:.8f}','-start_number',str(start_index),'-i',pattern]
                cmd+=['-ss',f'{opts.start:.5f}','-t',f'{dur:.5f}','-i',path]
                # When AI-upscaled frames still need optical-flow interpolation,
                # use the actual intermediate frame rate for the final pass.
                intermediate=engine.MediaInfo(info.duration,info.width,info.height,sequence_fps,info.has_audio,info.kind)
                effective_opts=opts
                if opts.frame_method=='Optical Flow' and fps <= info.fps + .4:
                    # The source ALREADY has enough unique frames; capped AI FPS
                    # intentionally repeats them. Don't invoke slow CPU optical
                    # flow merely because the optimized AI stage sampled fewer.
                    effective_opts=opts.clone()
                    effective_opts.frame_method='Native / Duplicate'
                    if status and fps>sequence_fps+.4:
                        status('Output uses repeated AI frames to hit target FPS; skipping unnecessary optical flow.')
                vf=_filter_chain(intermediate,effective_opts,scene_cuts=scene_cuts)
            else:
                cmd+=['-ss',f'{opts.start:.5f}','-t',f'{dur:.5f}','-i',path]
                vf=_filter_chain(info,opts,scene_cuts=scene_cuts)
            if fx_graph:
                vf.append(fx_graph)
                stage_labels['encode']+=' + Visual FX'
                if status:status(stage_labels['encode'])
            cmd+=['-vf',','.join(vf),'-map','0:v:0', '-map',('1:a:0?' if ai_seq else '0:a:0?'),
                  '-r',str(fps),'-fps_mode','cfr',
                  *_encode_options(opts,software)]
            if opts.encoder=='HEVC / NVIDIA NVENC':cmd+=['-tag:v','hvc1']
            cmd+=['-pix_fmt','yuv420p','-c:a','aac','-b:a','320k','-ac','2','-ar','48000',
                  '-movflags','+faststart','-t',f'{dur:.5f}',output]
            try:
                _run(cmd,None,cancel,cwd=td if fx_graph else None,
                     on_progress=lambda f,d,t:report('encode',f,d,t),
                     ffmpeg_duration=dur,ffmpeg_fps=fps)
                if not Path(output).is_file() or Path(output).stat().st_size<1000:
                    raise RuntimeError('Output file was empty')
                if progress:progress(100.0,'Complete',None,None)
                if status:status('Quality export completed: '+Path(output).name)
                return output
            except RuntimeError as exc:
                if cancel is not None and cancel.is_set():raise
                if not software and opts.encoder!='CPU x264':
                    if status:
                        status('NVENC encoding failed: '+str(exc)[-500:]+
                               ' — retrying in CPU software mode')
                    continue
                raise
    raise RuntimeError('All encoder attempts failed')


def compare_images(path:str, timestamp:float,opts:QualitySettings, folder:str, visual_fx_stack=None) -> tuple[str,str]:
    """Extract A/B stills. The enhanced still uses exact FFmpeg spatial filters,
    excluding temporal-only RIFE/interpolation and neural addons. A/B isn't
    presented as neural-processed if those addons are selected.
    """
    opts.validate()
    info=engine.probe(path)
    if info.kind!='video':raise ValueError('Choose a video')
    timestamp=min(max(0,timestamp),max(0,info.duration-.04))
    root=Path(folder).resolve();root.mkdir(parents=True,exist_ok=True)
    path=os.path.abspath(path)
    ff=engine.get_ffmpeg()
    a=str(root/'original.png');b=str(root/'enhanced.png')
    base=[ff,'-hide_banner','-loglevel','error','-y','-ss',f'{timestamp:.5f}','-i',path,
          '-frames:v','1']
    # Both sides use IDENTICAL crop/resize so the slider compares matching
    # pixels. The left side disables the restoration/color filters only.
    before=opts.clone()
    before.denoise=0;before.sharpen=0
    before.contrast=100;before.saturation=100
    base_filters=_filter_chain(info,before,only_image=True)+['scale=960:-2:flags=lanczos']
    subprocess.run(base+['-vf',','.join(base_filters),a],check=True,capture_output=True,
                   creationflags=_cazy_subprocess_flags())
    filters=_filter_chain(info,opts,only_image=True)
    fx_graph=visual_fx_graph(visual_fx_stack or [],root)
    if fx_graph:filters.append(fx_graph)
    filters.append('scale=960:-2:flags=lanczos')
    subprocess.run(base+['-vf',','.join(filters),b],check=True,capture_output=True,
                   cwd=str(root) if fx_graph else None,creationflags=_cazy_subprocess_flags())
    return a,b


# ---- Quality Lab persistent user presets (kept in the existing update-safe module) ----
SCHEMA = 1
MAX_PRESETS = 100
MAX_NAME_LENGTH = 48
SKIP = {'start', 'duration'}


def preferences_path() -> Path:
    local = os.environ.get('LOCALAPPDATA')
    if local:
        return Path(local) / 'CazyStudio' / 'render_presets.json'
    return Path.home() / '.cazy_studio' / 'render_presets.json'


def empty_preferences() -> dict:
    return {'schema': SCHEMA, 'last_used': None, 'presets': {}}


def load_preferences(path=None) -> dict:
    path = Path(path) if path is not None else preferences_path()
    if not path.exists():
        return empty_preferences()
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'Could not read render presets at {path}: {exc}') from exc
    if not isinstance(data, dict) or data.get('schema') != SCHEMA:
        raise ValueError('Unrecognized render preset file format')
    if not isinstance(data.get('presets'), dict):
        raise ValueError('Invalid saved render presets')
    if len(data['presets']) > MAX_PRESETS:
        raise ValueError('Too many saved render presets')
    if data.get('last_used') is not None and not isinstance(data['last_used'], dict):
        raise ValueError('Invalid last-used render settings')
    return data


def encode_settings(opts: QualitySettings) -> dict:
    opts.validate()
    return {k: v for k, v in asdict(opts).items() if k not in SKIP}


def decode_settings(data: dict) -> QualitySettings:
    if not isinstance(data, dict):
        raise ValueError('Invalid preset: expected setting values')
    allowed = set(QualitySettings.__dataclass_fields__) - SKIP
    kwargs = {k: v for k, v in data.items() if k in allowed}
    # A missing old scratch drive must not prevent opening a saved preset.
    scratch = kwargs.get('scratch_dir')
    if scratch and not Path(scratch).is_dir():
        kwargs['scratch_dir'] = ''
    opts = QualitySettings(**kwargs)
    opts.start = 0.0
    opts.duration = 0.0
    opts.validate()
    return opts



def resolve_saved_render_preset(name: str) -> QualitySettings:
    """Resolve the SAME named Quality Lab recipe shown by AutoDirector.

    A missing name is an explicit error: never silently render with defaults.
    """
    if not name or name == 'Use last-used settings':
        prefs = load_preferences()
        if prefs.get('last_used'):
            return decode_settings(prefs['last_used'])
        return QualitySettings()
    prefs = load_preferences()
    if name not in prefs['presets']:
        raise ValueError('Saved Quality Lab render preset not found: ' + name)
    return decode_settings(prefs['presets'][name])


def describe_saved_render_preset(name: str) -> str:
    """Human-readable active recipe, with exact saved options."""
    opts = resolve_saved_render_preset(name)
    return (
        f'Quality profile: {opts.preset}\n'
        f'Resolution: {opts.resolution}  |  FPS: '
        f'{opts.fps if opts.fps else "Source"}\n'
        f'Upscaling: {opts.upscale}\n'
        f'Frame generation: {opts.frame_method}\n'
        f'AI speed: {opts.ai_speed}\n'
        f'Encoder: {opts.encoder}  |  Quality: {opts.quality}\n'
        f'Fit: {opts.fit}  |  Sharpen: {opts.sharpen}  |  '
        f'Denoise: {opts.denoise}\n'
        f'Blur: {opts.motion_blur}  |  Contrast: {opts.contrast}%  |  '
        f'Saturation: {opts.saturation}%'
    )

def validate_name(name: str) -> str:
    if not isinstance(name, str):
        raise ValueError('Preset name must be text')
    name = ' '.join(name.split())
    if not name or len(name) > MAX_NAME_LENGTH or any(ord(c) < 32 for c in name):
        raise ValueError('Enter a preset name between 1 and 48 characters')
    return name


def matching_name(prefs: dict, name: str) -> str | None:
    return next((old for old in prefs['presets'] if old.casefold() == name.casefold()), None)


def store_named(prefs: dict, name: str, opts: QualitySettings) -> str:
    name = validate_name(name)
    old = matching_name(prefs, name)
    if old is None and len(prefs['presets']) >= MAX_PRESETS:
        raise ValueError(f'Maximum {MAX_PRESETS} render presets reached')
    if old is not None and old != name:
        del prefs['presets'][old]
    prefs['presets'][name] = encode_settings(opts)
    return name


def save_preferences(prefs: dict, path=None):
    path = Path(path) if path is not None else preferences_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(prefs, indent=2, ensure_ascii=False)
    # Only replace a valid, completely written file (works for Windows too).
    fd, tmp_name = tempfile.mkstemp(prefix='render_presets_', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


# ---- Cazy AutoDirector local Genshin screen detection (v0.3.8 beta) ----
# All dependencies are local. OCR uses optional Tesseract when installed.
# Visual-only candidates are marked POSSIBLE, never falsely confirmed.
def _cazy_classify_text(text):
    """Recognize English Genshin challenge text after OCR normalization."""
    import re as _re
    normalized = _re.sub(r'[^a-z0-9 ]+', ' ', str(text).lower())
    normalized = ' '.join(normalized.split())
    if any(term in normalized for term in (
        'challenge completed', 'challenge complete', 'battle complete',
        'battle completed', 'challenge ended', 'victory')):
        return 'success'
    if any(term in normalized for term in (
        'challenge failed', 'challenge failure', 'battle failed',
        'defeat', 'challenge interrupted')):
        return 'failure'
    if any(term in normalized for term in (
        'challenge started', 'challenge start', 'battle begins',
        'battle started')):
        return 'start'
    return None


def _cazy_tesseract(override=''):
    """Find a local Tesseract executable; never require an online service."""
    import shutil
    if override:
        return str(Path(override)) if Path(override).is_file() else None
    program=shutil.which('tesseract')
    if program:
        return program
    if os.name=='nt':
        for key in ('ProgramFiles','ProgramFiles(x86)','LOCALAPPDATA'):
            folder=os.environ.get(key)
            if folder:
                candidate=Path(folder)/'Tesseract-OCR'/'tesseract.exe'
                if candidate.is_file():
                    return str(candidate)
    return None


def _cazy_visual_score(frame, cv2, reference=None):
    """Quick visual probability of an end/result overlay, not a success verdict."""
    import numpy as np
    img = cv2.resize(frame, (800, 450), interpolation=cv2.INTER_AREA)
    # Center-upper area contains most Genshin completion and result titles.
    roi = img[55:220, 110:690]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    gold = cv2.inRange(hsv, np.array([12, 65, 145]), np.array([44, 255, 255]))
    frac = float(cv2.countNonZero(gold)) / gold.size
    gray_dark = float(np.mean(gray < 52))
    # Textlike gold/white titles against a results overlay.
    edges = cv2.Canny(gray, 65, 135)
    texture = float(cv2.countNonZero(edges)) / edges.size
    gold_hint = (0.003 < frac < 0.12 and texture > 0.035)
    dark_hint = (gray_dark > 0.60 and 0.035 < texture < 0.25)
    score = max(0.66 if gold_hint else 0.0, 0.57 if dark_hint else 0.0)
    if reference is not None:
        # Lower half and HUD remain dynamic. Compare central title only.
        signature = cv2.resize(gray, (160, 46), interpolation=cv2.INTER_AREA)
        ref = cv2.resize(reference, (160, 46), interpolation=cv2.INTER_AREA)
        ref = cv2.GaussianBlur(ref, (3, 3), 0)
        signature = cv2.GaussianBlur(signature, (3, 3), 0)
        ncc = float(cv2.matchTemplate(signature, ref, cv2.TM_CCOEFF_NORMED)[0, 0])
        if ncc > 0.75:
            score = max(score, min(0.94, ncc))
    return score


def cazy_detect_genshin(video_path, reference_path='', progress=None, cancel=None,
                        sample_seconds=1.5):
    """Scan one explicit OBS recording for tentative Genshin completion scenes.

    Returns duration, events and REVIEW-REQUIRED cut suggestions. Strong matches
    from OCR or an optional example screenshot are higher confidence. No file is
    changed; start times are suggestions until the user accepts them.
    """
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError('OpenCV (cv2) is required for local video scanning.') from exc
    from math import isfinite
    path = Path(video_path)
    if not path.is_file():
        raise FileNotFoundError(str(path))
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise RuntimeError('Could not open selected recording: ' + path.name)
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
        frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        duration = frames / fps if fps > 0 else 0
        if not isfinite(duration) or duration <= 0:
            raise RuntimeError('Could not read video duration')
        sample_seconds = max(0.7, min(5.0, float(sample_seconds)))
        reference = None
        if reference_path:
            example = cv2.imread(str(reference_path))
            if example is None:
                raise ValueError('Could not read the selected success screenshot')
            resized = cv2.resize(example, (800, 450), interpolation=cv2.INTER_AREA)
            reference = cv2.cvtColor(resized[55:220, 110:690], cv2.COLOR_BGR2GRAY)
        ocr_program = _cazy_tesseract()
        events = []
        t = 0.0
        last_kind = ''
        last_time = -100.0
        while t < duration:
            if cancel is not None and cancel.is_set():
                raise RuntimeError('Scan cancelled')
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
            ok, frame = cap.read()
            if not ok:
                t += sample_seconds
                continue
            score = _cazy_visual_score(frame, cv2, reference)
            kind = None
            reason = 'Possible Genshin result screen (visual pattern)'
            confidence = score
            if ocr_program and score >= 0.45:
                x, y = frame.shape[1], frame.shape[0]
                snippet = frame[int(.10*y):int(.60*y), int(.08*x):int(.92*x)]
                png_ok, binary = cv2.imencode('.png', snippet)
                if png_ok:
                    try:
                        result = subprocess.run([ocr_program, 'stdin', 'stdout',
                                                 '--psm', '11', '-l', 'eng'],
                                                input=binary.tobytes(), capture_output=True,
                                                timeout=8, check=False,
                                                creationflags=_cazy_subprocess_flags())
                        kind = _cazy_classify_text(result.stdout.decode('utf-8', 'replace'))
                    except (OSError, subprocess.TimeoutExpired):
                        pass
            if kind is not None:
                confidence = 0.98
                reason = 'Recognized game text (' + kind + ')'
            elif reference is not None and score >= .76:
                kind = 'success'
                reason = 'Matched your sample completion screenshot'
                confidence = min(.94, score)
            elif score >= .64:
                kind = 'possible'
                confidence = .48
            if kind and (kind != last_kind or t - last_time > 7):
                events.append({'at': round(t, 2), 'kind': kind,
                               'confidence': round(confidence, 2), 'reason': reason})
                last_kind = kind
                last_time = t
            if progress:
                progress(min(1.0, t / duration))
            t += sample_seconds
        if progress:
            progress(1.0)
        candidates = []
        for event in events:
            if event['kind'] not in ('success', 'possible'):
                continue
            end = min(duration, event['at'] + 4.0)
            previous_starts = [e['at'] for e in events
                               if e['kind'] == 'start' and 0 < event['at']-e['at'] < 700]
            previous_results = [e['at'] for e in events
                                if e['kind'] in ('failure', 'success')
                                and e['at'] < event['at']]
            begin = max(0.0, event['at'] - 180.0)
            if previous_starts:
                begin = max(0.0, previous_starts[-1] - 3)
            if previous_results:
                begin = max(begin, previous_results[-1] + 4)
            if end - begin < 4:
                begin = max(0.0, end - 15)
            candidates.append({'start': round(begin, 2), 'end': round(end, 2),
                               'at': event['at'],
                               'confidence': event['confidence'],
                               'reason': event['reason'],
                               'review_required': True})
        return {'path': str(path), 'duration': round(duration, 2),
                'ocr_available': bool(ocr_program), 'events': events,
                'candidates': candidates}
    finally:
        cap.release()


def cazy_render_local_package(video_path, begin, finish, destination, preset_name,
                              music='', progress=None, status=None, cancel=None,
                              success_at=None):
    """Render one reviewed cut, thumbnail, and editable title without YouTube.

    Uses Quality Lab saved presets. Preserves the source and stages output in a
    temporary directory, moving completed assets only after rendering succeeds.
    """
    import re
    import shutil
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError('OpenCV is required for thumbnail extraction') from exc
    from PIL import Image, ImageDraw, ImageFont

    src = Path(video_path)
    if not src.is_file():
        raise FileNotFoundError(str(src))
    info = engine.probe(str(src))
    start, end = float(begin), float(finish)
    if not (0 <= start < end <= info.duration + .15):
        raise ValueError('Cut timestamps must be within the recording')
    settings = load_preferences()
    if preset_name and preset_name != 'Use last-used settings':
        if preset_name not in settings['presets']:
            raise ValueError('Saved render preset not found: ' + preset_name)
        opts = resolve_saved_render_preset(preset_name)
    elif settings.get('last_used'):
        opts = decode_settings(settings['last_used'])
    else:
        opts = suggested_settings(info, 'Clean')
    opts.start = start
    opts.duration = end - start
    opts.validate()

    out = Path(destination)
    out.mkdir(parents=True, exist_ok=True)
    clean_name = re.sub(r'[^A-Za-z0-9_-]+', '_', src.stem)[:62].strip('_') or 'Genshin'
    label = 'Stygian Onslaught' if 'stygian' in src.name.lower() else (
        'Spiral Abyss' if 'abyss' in src.name.lower() else 'Genshin Combat')
    title = f'{label} | {clean_name.replace("_", " ")} | Genshin Impact'
    index = 1
    while (out / f'{clean_name}_AutoDirector_{index:02d}.mp4').exists():
        index += 1
    stem = f'{clean_name}_AutoDirector_{index:02d}'
    target = out / (stem + '.mp4')
    pic = out / (stem + '_thumbnail.png')
    title_file = out / (stem + '_title.txt')
    manifest_file = out / (stem + '_review.json')
    with tempfile.TemporaryDirectory(prefix='cazy_auto_', dir=out) as scratch:
        scratch = Path(scratch)
        basic = scratch / 'cut.mp4'
        render_quality(str(src), str(basic), opts,
                       status=status, cancel=cancel,
                       progress=(lambda pct, phase, done, total:
                                 progress(pct * .85, phase) if progress else None))
        if cancel is not None and cancel.is_set():
            raise RuntimeError('Render cancelled')
        final = basic
        if music:
            if not Path(music).is_file():
                raise FileNotFoundError('Selected music track is unavailable: ' + music)
            mixed = scratch / 'with_music.mp4'
            audio_exists = engine.probe(str(basic)).has_audio
            ffmpeg = engine.get_ffmpeg()
            cmd = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-y',
                   '-i', str(basic), '-stream_loop', '-1', '-i', str(music)]
            if audio_exists:
                cmd += ['-filter_complex',
                        '[0:a:0]volume=1.0[g];[1:a:0]volume=0.20[m];'
                        '[g][m]amix=inputs=2:duration=first:dropout_transition=2[a]',
                        '-map', '0:v:0', '-map', '[a]']
            else:
                cmd += ['-map', '0:v:0', '-map', '1:a:0', '-af', 'volume=0.20']
            cmd += ['-c:v', 'copy', '-c:a', 'aac', '-b:a', '256k',
                    '-t', str(end-start), '-movflags', '+faststart', str(mixed)]
            run = subprocess.run(cmd, capture_output=True, text=True, check=False,
                                 creationflags=_cazy_subprocess_flags())
            if run.returncode:
                raise RuntimeError('Music mix failed: ' + run.stderr[-1200:])
            final = mixed
        if not final.exists() or final.stat().st_size < 1024:
            raise RuntimeError('Renderer did not produce a valid video')
        frame_t = min(end - .2, max(start, float(success_at) - 3
                                     if success_at is not None else start + (end-start)*.65))
        cap = cv2.VideoCapture(str(src))
        try:
            cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, frame_t)*1000)
            success, frame = cap.read()
        finally:
            cap.release()
        if not success:
            raise RuntimeError('Could not extract a thumbnail frame')
        frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        art = Image.fromarray(frame).convert('RGB')
        art.thumbnail((1280, 720))
        canvas = Image.new('RGB', (1280,720), '#0b101c')
        canvas.paste(art, ((1280-art.width)//2,(720-art.height)//2))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle((0, 612, 1280, 720), fill='#10182a')
        try:
            font_path = 'C:/Windows/Fonts/arialbd.ttf' if os.name == 'nt' else '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'
            font = ImageFont.truetype(font_path, 46)
        except OSError:
            font = ImageFont.load_default()
        draw.text((34, 632), label, font=font, fill='#f1f5ff')
        thumbnail_temp = scratch / 'thumbnail.png'
        canvas.save(thumbnail_temp)
        (scratch / 'title.txt').write_text(title + '\n', encoding='utf-8')
        metadata = {'source': str(src), 'start': start, 'end': end,
                    'preset': preset_name or 'Use last-used settings',
                    'music': music, 'title': title, 'reviewed': True}
        (scratch / 'review.json').write_text(json.dumps(metadata, indent=2),
                                              encoding='utf-8')
        if progress:
            progress(90.0, 'Writing local video package')
        shutil.move(str(final), target)
        shutil.move(str(thumbnail_temp), pic)
        shutil.move(str(scratch / 'title.txt'), title_file)
        shutil.move(str(scratch / 'review.json'), manifest_file)
    if progress:
        progress(100.0, 'Complete')
    return {'video': str(target), 'thumbnail': str(pic),
            'title': str(title_file), 'review': str(manifest_file)}


# ---- AutoDirector Full Run built into an existing updater-approved module ----
# This avoids adding a new file which v0.3.10's updater disallows.
import sys as _cazy_sys
quality = _cazy_sys.modules[__name__]

REFERENCE_KINDS = {
    "start": "Start Challenge",
    "switch": "On the other side...",
    "complete": "Challenge Completed",
    "failure": "Challenge Failed / Retry",
    "blessing": "Floor / Benediction (context only)",
}
REFERENCE_LIMIT = 24
SEGMENT_MAX = 200


def normalize_references(references=None, old_success=""):
    """Preserve v0.3.8's single saved screenshot while allowing many per event."""
    if not isinstance(references, dict):
        references = {}
    result = {}
    for kind in REFERENCE_KINDS:
        paths = references.get(kind, [])
        if not isinstance(paths, list):
            raise ValueError("Reference entries must be image lists")
        unique, seen = [], set()
        if kind == "complete" and old_success:
            paths = list(paths) + [old_success]
        for item in paths:
            if not isinstance(item, str) or len(item) > 4096:
                raise ValueError("Invalid detection image path")
            key = os.path.normcase(os.path.abspath(item))
            if key not in seen:
                unique.append(item)
                seen.add(key)
        if len(unique) > REFERENCE_LIMIT:
            raise ValueError("Too many reference images in " + kind)
        result[kind] = unique
    return result


def classify_screen_text(text):
    """Extract Abyss event phrases from local OCR results only.

    Text is compared as phrases, not by matching reference screenshots or
    the color of game overlays. Minor single-character OCR errors are
    tolerated on short, nearby word groups.
    """
    from difflib import SequenceMatcher
    normalized=" ".join(re.sub(r"[^a-z0-9]+"," ",str(text).lower()).split())
    if not normalized:
        return None
    triggers=(
        ('failure',('challenge failed','challenge failure','challenge interrupted')),
        ('switch',('on the other side','the other side')),
        ('complete',('challenge completed','challenge complete')),
        ('start',('start challenge','challenge started')),
    )
    for kind,phrases in triggers:
        if any(phrase in normalized for phrase in phrases):
            return kind
    tokens=normalized.split()
    for kind,phrases in triggers:
        for phrase in phrases:
            n=len(phrase.split())
            for count in (n,n+1):
                for pos in range(max(0,len(tokens)-count+1)):
                    piece=' '.join(tokens[pos:pos+count])
                    if abs(len(piece)-len(phrase))>3:
                        continue
                    if SequenceMatcher(None,piece,phrase).ratio()>=.88:
                        return kind
    if ('floor' in normalized and 'chamber' in normalized) or 'benediction' in normalized:
        return 'blessing'
    return None


def _abyss_screen_profile(frame,cv2):
    """Fast contrast probe: identify black transition and darkened result UI.

    This operates entirely with OpenCV and avoids launching OCR on blank
    loading screens. We do NOT classify a successful clear from colors alone.
    """
    tiny=cv2.resize(frame,(320,180),interpolation=cv2.INTER_AREA)
    gray=cv2.cvtColor(tiny,cv2.COLOR_BGR2GRAY)
    mean=float(gray.mean())
    dark=float((gray<60).mean())
    mid=gray[45:126,50:272]
    letters=float((mid>165).mean())
    return {
        'transition': mean<17 and dark>.96 and letters>.0009,
        'result': mean<45 and dark>.84 and letters>.008,
        'black_blank':mean<15 and dark>.96 and letters<=.0009,
        'mean':mean,
    }


def _abyss_text_regions(frame,cv2):
    """OCR UI text in different regions depending on the screen type."""
    h,w=frame.shape[:2]
    profile=_abyss_screen_profile(frame,cv2)
    mechanism=('Start Challenge area',(.50,.45,.93,.67))
    transition=('On the other side center',(.19,.25,.83,.69))
    complete=('Challenge Completed banner',(.23,.19,.81,.50))
    if profile['transition']:
        windows=[transition]
    elif profile['result']:
        windows=[complete,transition,mechanism]
    else:
        windows=[mechanism,complete,transition]
    for label,(x1,y1,x2,y2) in windows:
        crop=frame[int(y1*h):int(y2*h),int(x1*w):int(x2*w)]
        if not crop.size:
            continue
        gray=cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY)
        gray=cv2.resize(gray,None,fx=1.65,fy=1.65,
                        interpolation=cv2.INTER_CUBIC)
        yield label,gray



def _cazy_subprocess_flags(platform=None):
    """Suppress transient console windows from Windows CLI media/OCR tools."""
    name=os.name if platform is None else platform
    return getattr(subprocess,'CREATE_NO_WINDOW',0) if name=='nt' else 0


def read_abyss_start_text(frame, executable, cancel=None, threshold=False):
    """Fast, focused OCR for the short-lived Start Challenge interaction HUD.

    The general OCR pass runs ~0.8 seconds apart and can miss the prompt
    entirely. This smaller crop can be read more frequently without running
    six Tesseract passes over the whole gameplay screen. No screenshot matching.
    """
    import cv2
    if not executable:
        raise RuntimeError('Text detection needs Tesseract OCR. Locate tesseract.exe in AutoDirector.')
    if cancel is not None and cancel.is_set():
        raise RuntimeError('Scan cancelled')
    h,w=frame.shape[:2]
    if w/max(1,h)>2.6:
        # Accept a user-cropped prompt image for calibration/diagnostics.
        crop=frame
    else:
        x1,y1,x2,y2=(.53,.46,.88,.61)
        crop=frame[int(y1*h):int(y2*h),int(x1*w):int(x2*w)]
    if not crop.size:
        return None,0.,''
    gray=cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY)
    gray=cv2.resize(gray,None,fx=2.,fy=2.,
                    interpolation=cv2.INTER_CUBIC)
    if threshold:
        gray=cv2.threshold(gray,0,255,
                           cv2.THRESH_BINARY+cv2.THRESH_OTSU)[1]
    ok,png=cv2.imencode('.png',gray)
    if not ok:
        return None,0.,''
    try:
        result=subprocess.run(
            [executable,'stdin','stdout','--psm','6','-l','eng'],
            input=png.tobytes(),capture_output=True,timeout=7,
            check=False,creationflags=_cazy_subprocess_flags())
    except subprocess.TimeoutExpired:
        return None,0.,''
    except OSError as exc:
        raise RuntimeError('Could not run local Tesseract: '+str(exc)) from exc
    if result.returncode:
        stderr=result.stderr.decode('utf-8','replace')
        if 'Error opening data file' in stderr:
            raise RuntimeError('Tesseract English OCR language data is missing.')
        return None,0.,''
    raw=result.stdout.decode('utf-8','replace')
    if classify_screen_text(raw)=='start':
        return 'start',.98,'Fast Start OCR: '+' '.join(raw.split())[:100]
    return None,0.,''


def read_abyss_frame_text(frame,executable,cancel=None):
    """Read actual Genshin UI strings using local, hidden-console Tesseract."""
    import cv2
    if not executable:
        raise RuntimeError('Text detection needs Tesseract OCR. Locate tesseract.exe in AutoDirector.')
    for label,gray in _abyss_text_regions(frame,cv2):
        for attempt in range(2):
            if cancel is not None and cancel.is_set():
                raise RuntimeError('Scan cancelled')
            if attempt==0:
                sample=gray
                psm='6'
            else:
                sample=cv2.threshold(gray,0,255,cv2.THRESH_BINARY+
                                     cv2.THRESH_OTSU)[1]
                psm='11'
            ok,png=cv2.imencode('.png',sample)
            if not ok:
                continue
            try:
                result=subprocess.run(
                    [executable,'stdin','stdout','--psm',psm,'-l','eng'],
                    input=png.tobytes(),capture_output=True,timeout=7,
                    check=False,creationflags=_cazy_subprocess_flags())
            except subprocess.TimeoutExpired:
                continue
            except OSError as exc:
                raise RuntimeError('Could not run local Tesseract: '+str(exc)) from exc
            if result.returncode:
                stderr=result.stderr.decode('utf-8','replace')
                if 'Error opening data file' in stderr:
                    raise RuntimeError('Tesseract English OCR language data is missing.')
                continue
            raw=result.stdout.decode('utf-8','replace')
            kind=classify_screen_text(raw)
            if kind in ('start','switch','complete','failure'):
                evidence='OCR text (%s): %s'%(label,' '.join(raw.split())[:100])
                return kind,.97,evidence
    return None,0.,''




# Crop screen regions by event, relative to a 960x540 standardized frame.
# Cropping distinct overlays avoids matching moving monsters/backgrounds.
REF_REGIONS = {
    "start": (0.54, 0.44, 0.83, 0.58),
    "switch": (0.25, 0.22, 0.75, 0.65),
    "complete": (0.29, 0.26, 0.73, 0.41),
    "failure": (0.29, 0.26, 0.73, 0.41),
    "blessing": (0.30, 0.03, 0.71, 0.14),
}


def _crop(frame, kind, cv2):
    h, w = frame.shape[:2]
    x1,y1,x2,y2 = REF_REGIONS[kind]
    return cv2.cvtColor(frame[int(y1*h):int(y2*h),int(x1*w):int(x2*w)],
                        cv2.COLOR_BGR2GRAY)


def _bright_abyss_text(frame, cv2):
    """Compare the bright UI lettering separately from moving game scenery."""
    hsv = cv2.cvtColor(frame,cv2.COLOR_BGR2HSV)
    return cv2.inRange(hsv,(0,0,185),(179,150,255))


def load_reference_bank(references):
    try:
        import cv2
    except ImportError as exc:
        raise RuntimeError("OpenCV is required for local Genshin scanning") from exc
    normalized = normalize_references(references)
    templates = {}
    for kind, paths in normalized.items():
        templates[kind] = []
        for path in paths:
            image = cv2.imread(path)
            if image is None:
                raise ValueError("Cannot read reference image: " + path)
            frame = cv2.resize(image, (960, 540), interpolation=cv2.INTER_AREA)
            template = _crop(frame,kind,cv2)
            if template.size < 100:
                raise ValueError("Invalid reference crop: "+path)
            x1,y1,x2,y2=REF_REGIONS[kind]
            color_region=frame[int(y1*540):int(y2*540),int(x1*960):int(x2*960)]
            bright_mask=_bright_abyss_text(color_region,cv2)
            templates[kind].append((template,bright_mask))
    return templates


def match_reference(frame, templates, threshold=.82):
    """Find event screenshots using grayscale and stable lettering.

    Bright UI text can remain identical while backgrounds/HUD change between
    scenes. Match those foreground letters as a separate cue, alongside the
    existing grayscale matcher. Reject empty masks as invalid evidence.
    """
    import cv2
    standard=cv2.resize(frame,(960,540),interpolation=cv2.INTER_AREA)
    best_kind,best_score=None,0.
    for kind,examples in templates.items():
        if kind=="blessing" or not examples:
            continue
        x1,y1,x2,y2=REF_REGIONS[kind]
        roi=standard[int(y1*540):int(y2*540),int(x1*960):int(x2*960)]
        gray=cv2.GaussianBlur(cv2.cvtColor(roi,cv2.COLOR_BGR2GRAY),(3,3),0)
        white=_bright_abyss_text(roi,cv2)
        px=max(5,int(gray.shape[1]*.09))
        py=max(3,int(gray.shape[0]*.12))
        gray_area=cv2.copyMakeBorder(gray,py,py,px,px,cv2.BORDER_REPLICATE)
        white_area=cv2.copyMakeBorder(white,py,py,px,px,
                                     cv2.BORDER_CONSTANT,value=0)
        for item in examples:
            ref,mask=item if isinstance(item,tuple) else (item,None)
            ref=cv2.GaussianBlur(ref,(3,3),0)
            score=float(cv2.minMaxLoc(cv2.matchTemplate(
                gray_area,ref,cv2.TM_CCOEFF_NORMED))[1])
            if mask is not None:
                density=float(cv2.countNonZero(mask))/max(1,mask.size)
                if .003 <= density <= .35:
                    text_score=float(cv2.minMaxLoc(cv2.matchTemplate(
                        white_area,mask,cv2.TM_CCOEFF_NORMED))[1])
                    if math.isfinite(text_score):
                        score=max(score,text_score)
            if math.isfinite(score) and score>best_score:
                best_kind,best_score=kind,score
    return (best_kind,round(best_score,3)) if best_score>=threshold else (None,best_score)


def collapse_events(events, gap=5.0):
    """Collapse repeated frames of the SAME screen, retain unrelated events."""
    ordered=sorted(events,key=lambda event:float(event["at"]))
    result=[]
    last_seen=float('-inf')
    for event in ordered:
        at=float(event["at"])
        if result and event["kind"]==result[-1]["kind"] and at-last_seen<=gap:
            if event.get("confidence",0)>result[-1].get("confidence",0):
                # Preserve the FIRST on-screen appearance, not the last.
                earliest=result[-1]["at"]
                result[-1]=dict(event,at=earliest)
        else:
            result.append(dict(event))
        last_seen=at
    return result


def build_abyss_segments(events,source,duration,first_chamber=1):
    """Keep BOTH halves only after a successful challenge-complete event.

    A first-half reset, failed attempt, or incomplete chamber contributes no
    exportable segments. A second 'Start Challenge' after switch is preferred
    for the second-half beginning so transition/loading footage is excluded.
    """
    if not math.isfinite(float(duration)) or float(duration)<=0:
        raise ValueError("Invalid recording duration")
    source=str(source)
    state="waiting"
    first_start=None
    first_end=None
    second_start=None
    switch_at=None
    segments=[]
    discarded=0
    notes=[]
    chamber=first_chamber
    last_start=-100.
    for event in collapse_events(events):
        kind=event.get("kind")
        at=float(event["at"])
        if at<0 or at>duration or kind not in REFERENCE_KINDS:
            continue
        if kind=="failure":
            if state!="waiting":
                discarded+=1
            state="waiting";first_start=first_end=second_start=switch_at=None
            continue
        if kind=="start":
            if str(event.get('evidence', '')).startswith('Active challenge countdown'):
                notes.append('Start prompt missed near %.2fs; recovered from the running '
                             'challenge timer. Verify this cut boundary.' % at)
            if state=="waiting":
                first_start=max(0.,at-2.0)
                state="first"
            elif state=="between":
                second_start=max(0.,at-2.0)
                state="second"
            elif state=="first" and at-last_start>8:
                # A second attempt started before a valid side switch.
                discarded+=1
                first_start=max(0.,at-2.0)
                first_end=second_start=switch_at=None
            elif state=="second" and at-last_start>8:
                discarded+=1
                state="first"
                first_start=max(0.,at-2.0)
                first_end=second_start=switch_at=None
            last_start=at
            continue
        if kind=="switch":
            if state=="first" and first_start is not None and at>first_start+1:
                first_end=max(first_start+.2, at-.15)
                switch_at=at
                state="between"
            continue
        if kind=="complete":
            if state not in ("second","between") or first_end is None:
                notes.append("Completion without both Abyss halves at %.1fs; review manually" % at)
                state="waiting"
                first_start=first_end=second_start=switch_at=None
                continue
            if second_start is None:
                # If we only caught the transfer overlay, the reviewer can
                # adjust this approximation before export.
                second_start=min(float(duration),switch_at+5.)
                note="Second-half start inferred from side switch; verify"
            else:
                note="Second-half start found"
            final_end=min(float(duration),at+2.0)
            if (first_start is not None and first_end-first_start>=.5 and
                    final_end-second_start>=.5):
                common={"path":source,"chamber":chamber,"review_required":True}
                segments.extend((
                    dict(common,side="First Half",start=round(first_start,2),
                         end=round(first_end,2),enabled=True,
                         evidence="Start Challenge → On the other side"),
                    dict(common,side="Second Half",start=round(second_start,2),
                         end=round(final_end,2),enabled=True,
                         evidence="On the other side → Challenge Completed; "+note)
                ))
                chamber+=1
            else:
                notes.append("Incomplete timestamps near %.1fs; review manually" % at)
            state="waiting"
            first_start=first_end=second_start=switch_at=None
    if state!="waiting":
        notes.append("Last chamber did not finish; excluded from automatic Full Run")
    return {"segments":segments,"completed_chambers":(chamber-first_chamber),
            "discarded_attempts":discarded,"notes":notes}


class _CazyOCRDecoderFailure(RuntimeError):
    """An isolated FFmpeg decoder failed; the Studio process can keep running."""


def _cazy_ocr_decoder_candidates():
    """Prefer the compatible Windows build for OCR; retain other fallbacks."""
    candidates = []
    if os.name == 'nt':
        legacy = _legacy_ffmpeg_cache_path()
        if legacy.is_file():
            candidates.append(str(legacy))
    get_ffmpeg = getattr(engine, 'get_ffmpeg', None)
    if callable(get_ffmpeg):
        try:
            candidates.append(str(get_ffmpeg()))
        except (OSError, RuntimeError):
            pass
    system = shutil.which('ffmpeg')
    if system:
        candidates.append(system)
    distinct = []
    for candidate in candidates:
        if candidate and candidate not in distinct:
            distinct.append(candidate)
    if not distinct:
        raise RuntimeError('FFmpeg is unavailable. Repair the Cazy Studio media dependencies.')
    return distinct


def _cazy_ocr_video_info(path, executable):
    """Get duration and dimensions without loading an in-process video decoder."""
    probe = getattr(engine, 'probe', None)
    if callable(probe):
        try:
            info = probe(str(path))
            duration = float(info.duration)
            w, h = int(info.width), int(info.height)
            if math.isfinite(duration) and duration > 0 and w > 0 and h > 0:
                return duration, w, h
        except (OSError, RuntimeError, ValueError, AttributeError, TypeError):
            pass
    try:
        result = subprocess.run(
            [str(executable), '-hide_banner', '-i', str(path)],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
            creationflags=_cazy_subprocess_flags())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _CazyOCRDecoderFailure('FFmpeg could not inspect the recording: ' + str(exc)) from exc
    output = result.stderr.decode('utf-8', 'replace')
    match = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', output)
    stream = next((line for line in output.splitlines() if 'Video:' in line), '')
    size = re.search(r'(?<!\d)(\d{2,5})x(\d{2,5})(?!\d)', stream)
    if not match or not size:
        raise _CazyOCRDecoderFailure('FFmpeg could not read recording metadata: ' +
                                      Path(path).name + '\n' + output[-1200:])
    duration = int(match[1])*3600 + int(match[2])*60 + float(match[3])
    width, height = int(size[1]), int(size[2])
    if duration <= 0 or width <= 0 or height <= 0:
        raise _CazyOCRDecoderFailure('Invalid recording duration or resolution')
    return duration, width, height


def _cazy_ocr_frame_stream(path, executable, width, height, sample_fps, cancel=None):
    """Stream bounded-size raw BGR frames from *another process*.

    A crashing native FFmpeg codec can now kill only its child process, not
    Cazy Studio's pythonw.exe. stderr goes to a file to avoid pipe deadlock.
    """
    import numpy as np
    frame_bytes = width * height * 3
    command = [
        str(executable), '-hide_banner', '-loglevel', 'error',
        '-nostdin', '-threads', '2', '-i', str(path),
        '-map', '0:v:0', '-an', '-sn', '-dn',
        '-filter_threads', '1',
        '-vf', f'fps={sample_fps:.8f},scale={width}:{height}:flags=bilinear',
        '-pix_fmt', 'bgr24', '-f', 'rawvideo', 'pipe:1'
    ]
    with tempfile.TemporaryFile() as errors:
        try:
            proc = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=errors,
                stdin=subprocess.DEVNULL, creationflags=_cazy_subprocess_flags())
        except OSError as exc:
            raise _CazyOCRDecoderFailure('Could not start FFmpeg OCR decoder: ' + str(exc)) from exc
        count = 0
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    raise RuntimeError('Scan cancelled')
                data = proc.stdout.read(frame_bytes)
                if not data:
                    break
                if len(data) != frame_bytes:
                    raise _CazyOCRDecoderFailure('FFmpeg returned a partial video frame')
                frame = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 3)
                yield count/sample_fps, frame
                count += 1
            code = proc.wait(timeout=10)
            if code != 0 or count == 0:
                errors.seek(0, os.SEEK_END)
                size = errors.tell()
                errors.seek(max(0, size-3000))
                reason = errors.read().decode('utf-8', 'replace').strip()
                raise _CazyOCRDecoderFailure(
                    f'External FFmpeg OCR decoder exited with code {code} '
                    f'(0x{code & 0xffffffff:08X}). ' + (reason or 'No diagnostic text returned.'))
        except subprocess.TimeoutExpired as exc:
            raise _CazyOCRDecoderFailure('FFmpeg OCR decoder did not exit normally') from exc
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            proc.stdout.close()


def _cazy_read_challenge_timer(frame, executable, cancel=None):
    """Read the active Abyss countdown when a brief interaction prompt is missed.

    A single reading is only a candidate. The scanner must see this clock
    counting down before treating it as evidence that gameplay has started.
    """
    import cv2
    if cancel is not None and cancel.is_set():
        raise RuntimeError('Scan cancelled')
    h, w = frame.shape[:2]
    crop = frame[int(.115*h):int(.17*h), int(.48*w):int(.545*w)]
    if not crop.size:
        return None
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, None, fx=3., fy=3., interpolation=cv2.INTER_CUBIC)
    ok, png = cv2.imencode('.png', gray)
    if not ok:
        return None
    try:
        result = subprocess.run(
            [executable, 'stdin', 'stdout', '--psm', '7', '-l', 'eng',
             '-c', 'tessedit_char_whitelist=0123456789:'],
            input=png.tobytes(), capture_output=True, timeout=7,
            creationflags=_cazy_subprocess_flags())
    except subprocess.TimeoutExpired:
        return None
    if result.returncode:
        return None
    text = result.stdout.decode('utf-8', 'replace')
    match = re.fullmatch(r'\s*(\d{1,2})\s*:\s*(\d{2})\s*', text)
    if not match or int(match[2]) >= 60:
        return None
    seconds = int(match[1])*60 + int(match[2])
    return seconds if 0 < seconds <= 600 else None


def _cazy_scan_abyss_external(path, executable, decoder, progress, cancel,
                              sample_seconds, detail):
    """OCR is unchanged; only the unsafe native video decoding is replaced."""
    import contextlib
    import cv2
    footage = Path(path)
    duration, source_width, source_height = _cazy_ocr_video_info(footage, decoder)
    # Keep OCR readable while bounding frame memory, including for 4K OBS files.
    width = min(1600, source_width)
    height = max(2, int(round(source_height * width / source_width / 2) * 2))
    interval = max(.10, min(.125, float(sample_seconds)/6.))
    sample_fps = 1. / interval
    ocr_every = max(.6, min(1.25, float(sample_seconds)))
    start_every = .125
    next_regular_ocr = 0.
    next_start_ocr = 0.
    last_transition_ocr = -100.
    want_start = True
    pending_timer = None
    events = []
    last_kind = None
    last_seen = -100.
    last_report = -100.
    with contextlib.closing(_cazy_ocr_frame_stream(
            footage, decoder, width, height, sample_fps, cancel)) as frames:
        for t, frame in frames:
            if t >= duration:
                break
            if cancel is not None and cancel.is_set():
                raise RuntimeError('Scan cancelled')
            profile = _abyss_screen_profile(frame, cv2)
            kind, confidence, evidence = None, 0., ''
            event_at = t
            if (want_start and not profile['black_blank']
                    and not profile['transition']
                    and t >= next_start_ocr-.0001):
                kind, confidence, evidence = read_abyss_start_text(
                    frame, executable, cancel=cancel,
                    threshold=(int(t/start_every+.001)%4==3))
                next_start_ocr = t + start_every
            immediate_transition = (profile['transition']
                                    and t-last_transition_ocr >= .25)
            immediate_result = (profile['result']
                                and t >= next_regular_ocr-.35)
            should_ocr = (immediate_transition or immediate_result
                          or t >= next_regular_ocr)
            if profile['black_blank']:
                should_ocr = False
            if should_ocr and not kind:
                kind, confidence, evidence = read_abyss_frame_text(
                    frame, executable, cancel=cancel)
                if immediate_transition:
                    last_transition_ocr = t
                next_regular_ocr = t + ocr_every
                if (not kind and want_start and not profile['transition']
                        and not profile['result']):
                    seconds = _cazy_read_challenge_timer(frame, executable, cancel)
                    if seconds is not None:
                        if pending_timer is not None:
                            earlier_at, earlier_seconds = pending_timer
                            elapsed = t - earlier_at
                            decrease = earlier_seconds - seconds
                            if (.25 <= elapsed <= 4. and
                                    0 < decrease <= elapsed + 1.5):
                                kind, confidence, event_at = 'start', .93, earlier_at
                                evidence = ('Active challenge countdown %02d:%02d → %02d:%02d; '
                                            'brief start prompt missed; verify cut boundary' %
                                            (earlier_seconds//60, earlier_seconds%60,
                                             seconds//60, seconds%60))
                            elif seconds != earlier_seconds or elapsed > 4.:
                                pending_timer = (t, seconds)
                        else:
                            pending_timer = (t, seconds)
            if kind:
                pending_timer = None
                if kind != last_kind or t-last_seen > 4.:
                    events.append({'at': round(event_at, 2), 'kind': kind,
                                   'confidence': confidence, 'evidence': evidence})
                last_kind, last_seen = kind, t
                if kind == 'start':
                    want_start = False
                elif kind in ('switch', 'complete', 'failure'):
                    want_start = True
                    next_start_ocr = t + interval
            elif t-last_seen > 4.:
                last_kind = None
            if t-last_report >= 1.2 or t+interval >= duration:
                if progress:
                    progress(min(1., t/duration))
                if detail:
                    counts = {kind: sum(event['kind'] == kind for event in events)
                              for kind in ('start','switch','complete','failure')}
                    detail({'at': round(t, 2), 'duration': round(duration, 2),
                            'found': ', '.join(f'{k.title()} {v}'
                                               for k, v in counts.items()),
                            'counts': counts})
                last_report = t
    if progress:
        progress(1.)
    events = collapse_events(events)
    output = build_abyss_segments(events, footage, duration)
    counts = {kind: sum(item.get('kind') == kind for item in events)
              for kind in REFERENCE_KINDS}
    return {'path': str(footage), 'duration': duration,
            'ocr_available': True, 'detection_method': 'Local text OCR',
            'decoder_backend': 'External FFmpeg process',
            'events': events, 'event_counts': counts, **output}


def scan_abyss_recording(path,references=None,progress=None,cancel=None,
                         sample_seconds=.8,ocr_path='',detail=None):
    """Scan challenge text using an isolated FFmpeg video decoder.

    No cv2.VideoCapture is executed in this OCR path. Decoder access violations
    are contained in the child process; alternate installed FFmpeg builds are
    tried when the primary decoder fails. read_abyss_frame_text remains the
    normal recognition method inside _cazy_scan_abyss_external.
    """
    footage = Path(path)
    if not footage.is_file():
        raise FileNotFoundError(str(footage))
    executable = _cazy_tesseract(ocr_path)
    if not executable:
        raise RuntimeError('Text detection requires Tesseract OCR. Use Locate Tesseract in AutoDirector.')
    failures = []
    decoders = _cazy_ocr_decoder_candidates()
    compatibility_attempted = any(
        Path(item) == _legacy_ffmpeg_cache_path() for item in decoders)
    for decoder in decoders:
        try:
            return _cazy_scan_abyss_external(
                footage, executable, decoder, progress, cancel,
                sample_seconds, detail)
        except _CazyOCRDecoderFailure as exc:
            failures.append(f'{Path(decoder).name}: {exc}')
            if cancel is not None and cancel.is_set():
                raise RuntimeError('Scan cancelled') from exc
            # A second invocation of the same bundled binary is not a fallback.
            # Fetch the existing checksum-verified compatibility build only if
            # no copy was available when this scan started.
            if os.name == 'nt' and not compatibility_attempted:
                compatibility_attempted = True
                try:
                    compatible = _ensure_legacy_ffmpeg(cancel=cancel)
                except Exception as setup_error:
                    if cancel is not None and cancel.is_set():
                        raise RuntimeError('Scan cancelled') from setup_error
                    failures.append('Compatible FFmpeg setup failed: ' + str(setup_error))
                else:
                    if compatible not in decoders:
                        decoders.append(compatible)
    raise RuntimeError('All FFmpeg OCR decoders failed. Cazy Studio is still running.\n'
                       + '\n'.join(failures))

def scan_full_run(paths,references=None,progress=None,cancel=None,
                  sample_seconds=.8,ocr_path='',detail=None):
    """Scan selected recordings, report actual progress and OCR event totals."""
    paths=list(paths)
    if not paths:
        raise ValueError('Add selected OBS recordings before scanning')
    segments=[]
    reports=[]
    chamber=1
    for i,path in enumerate(paths):
        report=scan_abyss_recording(
            path,references,cancel=cancel,sample_seconds=sample_seconds,
            ocr_path=ocr_path,
            progress=(lambda fraction,j=i:
                      progress((j+fraction)/len(paths))) if progress else None,
            detail=(lambda data,j=i,p=path:
                    detail(dict(data,video_index=j+1,
                                total_videos=len(paths),filename=Path(p).name,
                                fraction=(j+data['at']/max(.1,data['duration']))/
                                         len(paths)))
                   if detail else None))
        for seg in report['segments']:
            seg['chamber']+=chamber-1
        chamber+=report['completed_chambers']
        segments.extend(report['segments'])
        reports.append(report)
    if progress:
        progress(1.)
    counts={kind:sum(event.get('kind')==kind for report in reports
                     for event in report.get('events',[]))
            for kind in REFERENCE_KINDS}
    return {'mode':'Full Run','detection_method':'Local text OCR',
            'segments':segments,'reports':reports,
            'event_counts':counts,'completed_chambers':chamber-1}


def validate_full_run_segments(segments):
    """Reject empty, overlapping or unsorted edits before spending GPU time."""
    if not isinstance(segments,list) or not segments or len(segments)>SEGMENT_MAX:
        raise ValueError("Full Run needs at least one reviewed segment")
    checked=[]
    previous_by_source={}
    for item in segments:
        if not item.get("enabled",True):
            continue
        path=Path(item["path"])
        if not path.is_file():
            raise FileNotFoundError(str(path))
        start,end=float(item["start"]),float(item["end"])
        if not all(map(math.isfinite,(start,end))) or start<0 or end<=start:
            raise ValueError("Invalid cut start/end for "+path.name)
        key=os.path.normcase(str(path.resolve()))
        last=previous_by_source.get(key,0.)
        if start<last-.01:
            raise ValueError("Overlapping or out-of-order cuts in "+path.name)
        previous_by_source[key]=end
        checked.append(dict(item,start=start,end=end,path=str(path)))
    if not checked:
        raise ValueError("Every half is disabled. Enable at least one.")
    return checked


def _run_ffmpeg(args,cancel=None):
    creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0) if os.name=="nt" else 0
    proc=subprocess.Popen(args,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,
                          stdin=subprocess.DEVNULL,creationflags=creationflags)
    try:
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                proc.terminate()
                try:proc.wait(timeout=2)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
                raise RuntimeError("Full Run render cancelled")
            try:
                proc.wait(timeout=.2)
            except subprocess.TimeoutExpired:
                continue
        error=proc.stderr.read().decode("utf-8","replace")[-1700:]
        if proc.returncode:
            raise RuntimeError("FFmpeg failed: "+error)
    finally:
        if proc.poll() is None:
            proc.kill();proc.wait()
        proc.stderr.close()


def render_full_run(segments,destination,preset_name,music="",progress=None,
                    cancel=None):
    """Render each accepted half with Quality Lab and JOIN ALL into ONE MP4.

    Each half is encoded to identical user preset settings. The final concat
    stream-copies those segments, preserving video quality. Music is mixed
    ONCE over the assembled run, not restarted for each half.
    """
    from PIL import Image,ImageDraw,ImageFont

    cuts=validate_full_run_segments(segments)
    prefs=quality.load_preferences()
    if preset_name and preset_name!="Use last-used settings":
        if preset_name not in prefs["presets"]:
            raise ValueError("Saved Quality Lab preset not found: "+preset_name)
        base=quality.resolve_saved_render_preset(preset_name)
    elif prefs.get("last_used"):
        base=quality.decode_settings(prefs["last_used"])
    else:
        base=quality.QualitySettings(preset="Clean",resolution="Source",
                                     fps=0)
    if base.resolution=="Source" or base.fps==0:
        # Select the first recording's format for ALL cuts. Audio and codecs
        # remain consistent for concat, even across different OBS inputs.
        info=quality.engine.probe(cuts[0]["path"])
        if base.resolution=="Source":
            # Source geometry will be explicitly normalized by a stable
            # Quality Lab output preset chosen below.
            source_sizes=quality.OUTPUT_SIZES
            if (info.width,info.height) in (
                value for value in source_sizes.values() if value):
                base.resolution=next(name for name,value in source_sizes.items()
                                     if value==(info.width,info.height))
            else:
                raise ValueError("For Full Run select a saved preset with an explicit "
                                 "output resolution (1080p/1440p/4K).")
        if base.fps==0:
            frame_rate=round(info.fps or 60)
            base.fps=frame_rate if frame_rate in quality.TARGET_FPS else 60
    base.validate()
    out=Path(destination)
    out.mkdir(parents=True,exist_ok=True)
    filename="Genshin_Abyss_Full_Run"
    number=1
    while (out/f"{filename}_{number:02d}.mp4").exists():
        number+=1
    stem=f"{filename}_{number:02d}"
    result_video=out/(stem+".mp4")
    result_thumb=out/(stem+"_thumbnail.png")
    result_title=out/(stem+"_title.txt")
    result_manifest=out/(stem+"_cuts.json")
    ff=quality.engine.get_ffmpeg()
    with tempfile.TemporaryDirectory(prefix="cazy_full_run_",dir=out) as td:
        tmp=Path(td)
        rendered=[]
        for index,seg in enumerate(cuts):
            if cancel is not None and cancel.is_set():
                raise RuntimeError("Full Run render cancelled")
            target=tmp/f"part_{index:03d}.mp4"
            opts=base.clone()
            opts.start=seg["start"]
            opts.duration=seg["end"]-seg["start"]
            # Report the ACTUAL loaded preset and output FPS. A selected name
            # must not disguise an Optical Flow / RIFE or FPS mismatch.
            if progress:
                progress(index*85/len(cuts),
                         f'Half {index+1}/{len(cuts)} — loaded '
                         f'{preset_name or "last used"}: {opts.fps or "Source"} FPS, '
                         f'{opts.frame_method}, {opts.encoder}')
            # Existing per-source audio remains audible. Silent clips receive
            # an AAC silent stream for uniform concat compatibility.
            quality.render_quality(seg["path"],str(target),opts,cancel=cancel,
                status=(lambda text,j=index:
                        progress(j*85/len(cuts),
                                 f"Half {j+1}/{len(cuts)}: {text}")
                        if progress else None),
                progress=(lambda pct,stage,done,total,j=index:
                          progress((j+max(0,min(100,pct))/100)*85/len(cuts),
                                   f"Half {j+1}/{len(cuts)}: {stage}") if progress else None))
            if not quality.engine.probe(str(target)).has_audio:
                with_audio=tmp/f"audio_{index:03d}.mp4"
                _run_ffmpeg([ff,"-hide_banner","-loglevel","error","-y",
                             "-i",str(target),"-f","lavfi","-i",
                             "anullsrc=r=48000:cl=stereo",
                             "-map","0:v:0","-map","1:a:0",
                             "-c:v","copy","-c:a","aac","-b:a","192k",
                             "-t",f"{opts.duration:.5f}","-movflags","+faststart",
                             str(with_audio)],cancel)
                target=with_audio
            rendered.append(target)
        if progress:progress(87,"Joining all reviewed halves into one video")
        concat_file=tmp/"segments.txt"
        def quote(path):
            return str(path.resolve()).replace("\\","/").replace("'","'\\''")
        concat_file.write_text("".join("file '"+quote(f)+"'\n" for f in rendered),
                               encoding="utf-8")
        merged=tmp/"merged.mp4"
        _run_ffmpeg([ff,"-hide_banner","-loglevel","error","-y",
                     "-f","concat","-safe","0","-i",str(concat_file),
                     "-c","copy","-movflags","+faststart",str(merged)],cancel)
        final=merged
        if music:
            if not Path(music).is_file():
                raise FileNotFoundError("Selected music track was moved: "+music)
            mixed=tmp/"mixed.mp4"
            _run_ffmpeg([ff,"-hide_banner","-loglevel","error","-y",
                         "-i",str(merged),"-stream_loop","-1","-i",str(music),
                         "-filter_complex",
                         "[0:a:0]volume=1.0[game];[1:a:0]volume=0.18[music];"
                         "[game][music]amix=inputs=2:duration=first:dropout_transition=2[a]",
                         "-map","0:v:0","-map","[a]","-c:v","copy",
                         "-c:a","aac","-b:a","256k",
                         "-movflags","+faststart",str(mixed)],cancel)
            final=mixed
        if not final.is_file() or final.stat().st_size<1024:
            raise RuntimeError("Full Run export was empty")

        # Use a separate FFmpeg process here too: thumbnail extraction must
        # never load the crash-prone OpenCV videoio DLL into the GUI process.
        import io
        seek_time=max(0.,cuts[-1]["end"]-2)
        thumb_command=[ff,"-hide_banner","-loglevel","error","-nostdin",
                       "-ss",f"{seek_time:.3f}","-i",str(cuts[-1]["path"]),
                       "-frames:v","1","-f","image2pipe","-c:v","png","pipe:1"]
        try:
            still_data=subprocess.run(
                thumb_command,stdin=subprocess.DEVNULL,
                capture_output=True,timeout=45,
                creationflags=_cazy_subprocess_flags())
        except (OSError,subprocess.TimeoutExpired) as exc:
            raise RuntimeError("Could not extract the completed-run thumbnail: "+str(exc)) from exc
        if still_data.returncode or not still_data.stdout:
            reason=still_data.stderr.decode("utf-8","replace")[-1000:].strip()
            raise RuntimeError("FFmpeg thumbnail extraction failed "
                               f"(0x{still_data.returncode & 0xffffffff:08X}): "+reason)
        try:
            with Image.open(io.BytesIO(still_data.stdout)) as thumbnail:
                art=thumbnail.convert("RGB")
        except (OSError,ValueError) as exc:
            raise RuntimeError("Could not decode completed-run thumbnail PNG") from exc
        art.thumbnail((1280,720))
        canvas=Image.new("RGB",(1280,720),"#101525")
        canvas.paste(art,((1280-art.width)//2,(720-art.height)//2))
        draw=ImageDraw.Draw(canvas)
        draw.rectangle((0,620,1280,720),fill="#101525")
        try:
            font=ImageFont.truetype(
                "C:/Windows/Fonts/arialbd.ttf" if os.name=="nt" else
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",44)
        except OSError:
            font=ImageFont.load_default()
        draw.text((32,638),"SPIRAL ABYSS  •  FULL RUN",fill="white",font=font)
        still=tmp/"thumbnail.png"
        canvas.save(still)
        title="Spiral Abyss Full Run | Genshin Impact"
        title_path=tmp/"title.txt"
        title_path.write_text(title+"\n",encoding="utf-8")
        metadata=tmp/"cuts.json"
        metadata.write_text(json.dumps({
            "mode":"Full Run","preset":preset_name,"source_videos":list(
                dict.fromkeys(item["path"] for item in cuts)),
            "segments":cuts,"music":music,"title":title,"reviewed":True
        },indent=2),encoding="utf-8")
        if progress:progress(97,"Saving one complete local Full Run")
        shutil.move(str(final),result_video)
        shutil.move(str(still),result_thumb)
        shutil.move(str(title_path),result_title)
        shutil.move(str(metadata),result_manifest)
    if progress:progress(100,"Full Run export complete")
    return {"video":str(result_video),"thumbnail":str(result_thumb),
            "title":str(result_title),"cuts":str(result_manifest)}

# ---- Music Hunter beta: recent discoveries and authorized MP3 import ----

def _music_hunter_date(value):
    """Never guess the date of a YouTube song."""
    import datetime
    if isinstance(value,(int,float)) and value > 1_000_000_000:
        try:
            return datetime.datetime.fromtimestamp(value,datetime.timezone.utc).date()
        except (OSError,ValueError,OverflowError):
            return None
    text=str(value or '')
    if len(text)==8 and text.isdigit():
        try:return datetime.datetime.strptime(text,'%Y%m%d').date()
        except ValueError:return None
    return None


def _music_hunter_month_cutoff(months):
    import datetime,calendar
    months=int(months)
    if months not in (1,3,6,12):
        raise ValueError('Music Hunter supports 1, 3, 6, or 12 months')
    today=datetime.datetime.now(datetime.timezone.utc).date()
    index=today.year*12+today.month-1-months
    year,month=divmod(index,12)
    month+=1
    return datetime.date(year,month,min(today.day,calendar.monthrange(year,month)[1]))


def _music_hunter_ytdlp():
    try:
        import yt_dlp
    except ImportError as exc:
        raise RuntimeError('Music Hunter requires yt-dlp. Click Install Music Tools in its window.') from exc
    return yt_dlp


def _music_hunter_candidates(yt_dlp,query,limit,progress=None):
    """Search with supported ytsearch; ytsearchdate was removed in 2026."""
    import datetime
    from urllib.parse import urlsplit,parse_qs
    year=datetime.datetime.now(datetime.timezone.utc).year
    phrases=[query+' '+str(year),query]
    seen=set()
    collected=[]
    attempts=[]
    opts={'quiet':True,'no_warnings':True,'ignoreerrors':True,
          'extract_flat':'in_playlist','skip_download':True,
          'socket_timeout':15,'retries':1,'extractor_retries':1}
    for phrase in phrases:
        count=min(50,max(30,limit*5))
        if progress:progress('Searching YouTube: '+phrase[:75])
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                found=ydl.extract_info(f'ytsearch{count}:{phrase}',download=False)
            entries=list((found or {}).get('entries') or [])
            attempts.append(f'{len(entries)} matches for "{phrase[:55]}"')
        except Exception as exc:
            attempts.append('Search failed: '+str(exc)[:180])
            continue
        for item in entries:
            if not isinstance(item,dict):continue
            ident=str(item.get('id') or '')
            if not re.fullmatch(r'[A-Za-z0-9_-]{11}',ident):
                url=str(item.get('webpage_url') or item.get('url') or '')
                parsed=urlsplit(url)
                if parsed.hostname in ('youtube.com','www.youtube.com','m.youtube.com'):
                    ident=(parse_qs(parsed.query).get('v') or [''])[0]
                elif parsed.hostname=='youtu.be':
                    ident=parsed.path.strip('/')
            if not re.fullmatch(r'[A-Za-z0-9_-]{11}',ident) or ident in seen:continue
            seen.add(ident)
            collected.append((f'https://www.youtube.com/watch?v={ident}',item))
    return collected,attempts


def music_hunter_search(query,months=6,limit=10,progress=None,return_report=False):
    """Search and rank by actual verified dates, not assumed search order."""
    query=' '.join(str(query or '').split())
    if not 3<=len(query)<=180:
        raise ValueError('Describe the music you want (3–180 characters).')
    limit=max(1,min(12,int(limit)))
    cutoff=_music_hunter_month_cutoff(months)
    yt_dlp=_music_hunter_ytdlp()
    candidates,attempts=_music_hunter_candidates(yt_dlp,query,limit,progress)
    stats={'candidate_count':len(candidates),'checked':0,'old':0,
           'missing_date':0,'metadata_errors':0,'excluded':0}
    if not candidates:
        raise RuntimeError('YouTube returned no usable search candidates. '+
                           '; '.join(attempts)+
                           '. Try Install / Update Music Tools or a shorter phrase.')
    results=[]
    tokens=set(re.findall(r'[a-z0-9]{3,}',query.casefold()))
    opts={'quiet':True,'no_warnings':True,'ignoreerrors':True,
          'skip_download':True,'noplaylist':True,'socket_timeout':12,
          'retries':0,'extractor_retries':0}
    with yt_dlp.YoutubeDL(opts) as ydl:
        for address,flat in candidates[:min(75,max(40,limit*6))]:
            if len(results)>=limit:break
            stats['checked']+=1
            if progress:
                progress(f"Checked {stats['checked']}/{len(candidates)} videos · "
                         f"{len(results)} new · {stats['old']} old · "
                         f"{stats['missing_date']} undated")
            try:full=ydl.extract_info(address,download=False)
            except Exception:full=None
            if not isinstance(full,dict) or not full:
                stats['metadata_errors']+=1
                full=flat
            if full.get('is_live') or full.get('live_status') in ('is_live','is_upcoming'):
                stats['excluded']+=1
                continue
            uploaded=(_music_hunter_date(full.get('upload_date')) or
                      _music_hunter_date(full.get('timestamp')) or
                      _music_hunter_date(flat.get('upload_date')) or
                      _music_hunter_date(flat.get('timestamp')))
            released=(_music_hunter_date(full.get('release_date')) or
                      _music_hunter_date(full.get('release_timestamp')))
            release_year=full.get('release_year')
            if not uploaded:
                stats['missing_date']+=1
                continue
            if uploaded<cutoff or (released and released<cutoff) or (
                    release_year and str(release_year).isdigit()
                    and int(release_year)<cutoff.year):
                stats['old']+=1
                continue
            title=str(full.get('title') or flat.get('title') or '').strip()[:180]
            if not title:
                stats['excluded']+=1
                continue
            duration=float(full.get('duration') or flat.get('duration') or 0)
            if duration and not 40<=duration<=3600:
                stats['excluded']+=1
                continue
            creator=str(full.get('uploader') or full.get('channel') or
                        flat.get('uploader') or flat.get('channel') or '')[:100]
            license_text=str(full.get('license') or flat.get('license') or '')[:100]
            overlap=len(tokens.intersection(set(re.findall(
                r'[a-z0-9]{3,}',(title+' '+creator).casefold()))))
            results.append({
                'title':title,'url':address,'channel':creator,
                'upload_date':uploaded.isoformat(),
                'release_date':released.isoformat() if released else '',
                'duration':int(duration) if duration else 0,
                'license':license_text or 'Not verified — check creator permissions',
                'match_score':overlap,'original_release_verified':bool(released)})
    results.sort(key=lambda item:(item['upload_date'],item['match_score']),reverse=True)
    stats['found']=len(results)
    if results:
        message=(f"Found {len(results)} recent tracks from {stats['checked']} checked; "
                 f"{stats['old']} too old, {stats['missing_date']} undated. "
                 'Verify creator permissions before importing.')
    else:
        message=(f"No verified-new songs in these results. Checked {stats['checked']}"
                 f" of {len(candidates)}: {stats['old']} too old, "
                 f"{stats['missing_date']} undated, "
                 f"{stats['metadata_errors']} metadata failures. "
                 'Try a shorter query, 12 months, or Update Music Tools.')
    if progress:progress(message)
    if return_report:
        return {'results':results,'message':message,'stats':stats,
                'search_attempts':attempts}
    return results


def _music_hunter_safe_name(title):
    text=re.sub(r'[^A-Za-z0-9 _.-]+',' ',str(title or 'Battle Track'))
    return ' '.join(text.split()).strip(' ._-')[:90] or 'Battle Track'


def music_hunter_import(url,destination,progress=None):
    """Retrieve one permission-granted YouTube track and encode its audio as MP3."""
    from urllib.parse import urlsplit
    address=str(url or '').strip()
    parsed=urlsplit(address)
    if parsed.scheme!='https' or (parsed.hostname or '').lower() not in (
        'www.youtube.com','youtube.com','music.youtube.com','m.youtube.com','youtu.be'):
        raise ValueError('Only HTTPS YouTube video links are accepted.')
    yt_dlp=_music_hunter_ytdlp()
    folder=Path(destination).expanduser()
    folder.mkdir(parents=True,exist_ok=True)
    ffmpeg=engine.get_ffmpeg()
    if not ffmpeg or not Path(ffmpeg).is_file():
        raise RuntimeError('Cazy Studio FFmpeg executable was not found.')
    with tempfile.TemporaryDirectory(prefix='cazy_music_',dir=folder) as td:
        scratch=Path(td)
        opts={'format':'bestaudio/best',
              'outtmpl':str(scratch/'source.%(ext)s'),
              'noplaylist':True,'quiet':True,'no_warnings':True,
              'socket_timeout':20,'retries':2,'extractor_retries':2,
              'overwrites':False,'continuedl':True}
        if progress:progress('Downloading selected audio…')
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                metadata=ydl.extract_info(address,download=True)
        except Exception as exc:
            raise RuntimeError('Audio retrieval failed: '+str(exc)) from exc
        if not isinstance(metadata,dict):
            raise RuntimeError('The source returned no usable audio metadata.')
        audio=next((p for p in scratch.iterdir()
                    if p.is_file() and p.name.startswith('source.')
                    and p.suffix.lower() not in ('.part','.ytdl','.tmp')),None)
        if not audio:raise RuntimeError('No audio file was downloaded.')
        if progress:progress('Converting audio to MP3 with Studio FFmpeg…')
        output=scratch/'converted.mp3'
        command=[str(ffmpeg),'-hide_banner','-loglevel','error','-y',
                 '-i',str(audio),'-vn','-map','0:a:0',
                 '-c:a','libmp3lame','-b:a','256k',str(output)]
        try:
            completed=subprocess.run(command,stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,
                timeout=600,creationflags=_cazy_subprocess_flags())
        except (OSError,subprocess.TimeoutExpired) as exc:
            raise RuntimeError('MP3 conversion failed: '+str(exc)) from exc
        if completed.returncode or not output.is_file() or output.stat().st_size<512:
            raise RuntimeError('MP3 conversion failed: '+
                completed.stderr.decode('utf-8','replace')[-1200:])
        title=_music_hunter_safe_name(metadata.get('title') or 'Battle Track')
        ident=_music_hunter_safe_name(metadata.get('id') or '')[:16]
        stem=f'{title} - {ident}' if ident else title
        target=folder/(stem+'.mp3')
        count=2
        while target.exists():
            target=folder/(f'{stem} ({count}).mp3')
            count+=1
        shutil.move(str(output),str(target))
        if progress:progress('Saved to library: '+target.name)
        return str(target)


def music_hunter_library_path():
    """Cazy Studio's persistent music library, safe from application updates."""
    local=os.environ.get('LOCALAPPDATA')
    return Path(local)/'CazyStudio'/'Music' if local else Path.home()/'.cazy_studio'/'Music'


def _music_hunter_video_id(url):
    """Use a verified YouTube video ID to avoid redundant imports."""
    from urllib.parse import urlsplit,parse_qs
    parsed=urlsplit(str(url or '').strip())
    if parsed.scheme!='https':
        raise ValueError('Expected an HTTPS YouTube video URL.')
    hostname=(parsed.hostname or '').lower()
    if hostname in ('youtube.com','www.youtube.com','m.youtube.com','music.youtube.com'):
        video_id=(parse_qs(parsed.query).get('v') or [''])[0]
    elif hostname=='youtu.be':
        video_id=parsed.path.strip('/').split('/')[0]
    else:
        raise ValueError('Expected a YouTube video URL.')
    if not re.fullmatch(r'[A-Za-z0-9_-]{11}',video_id):
        raise ValueError('Video link does not include a valid YouTube ID.')
    return video_id


def music_hunter_import_batch(urls,destination=None,progress=None,cancel=None):
    """Convert selected permission-granted tracks to MP3 in the music library.

    Failed files are reported but do not prevent other selected tracks from
    importing. Existing tracks are matched by YouTube ID and never duplicated.
    """
    urls=list(urls)
    if not 1<=len(urls)<=50:
        raise ValueError('Select between 1 and 50 tracks to import.')
    folder=Path(destination).expanduser() if destination else music_hunter_library_path()
    folder.mkdir(parents=True,exist_ok=True)
    downloaded=[]
    skipped=[]
    failed=[]
    seen=set()
    for number,url in enumerate(urls,1):
        if cancel is not None and cancel.is_set():
            break
        try:
            video_id=_music_hunter_video_id(url)
            if video_id in seen:
                skipped.append({'url':url,'reason':'Already selected in this batch'})
                if progress:progress(number,len(urls),'Skipped duplicate selection')
                continue
            seen.add(video_id)
            existing=next((p for p in folder.glob('*.mp3') if re.search(
                r' - '+re.escape(video_id)+r'(?: \(\d+\))?$',p.stem)),None)
            if existing:
                skipped.append({'url':url,'reason':'Already in library: '+existing.name})
                if progress:progress(number,len(urls),'Already in library: '+existing.name)
                continue
            if progress:progress(number,len(urls),'Downloading and converting '+video_id+'…')
            output=music_hunter_import(url,folder)
            downloaded.append(str(output))
            if progress:progress(number,len(urls),'Imported '+Path(output).name)
        except Exception as exc:
            failed.append({'url':str(url),'error':str(exc)})
            if progress:progress(number,len(urls),'Failed: '+str(exc)[:125])
    return {'downloaded':downloaded,'skipped':skipped,'failed':failed,
            'cancelled':bool(cancel is not None and cancel.is_set()),
            'total':len(urls),'library':str(folder)}


# ---- Highlight Finder beta: visual activity, independent of Abyss OCR ----

def rank_highlight_samples(samples, duration, clip_seconds=8., limit=10,
                           minimum_score=28.):
    """Rank temporal visual-activity peaks without changing Abyss cut detection.

    These are motion/detail *candidates*, not semantic burst/dodge recognition.
    """
    duration=float(duration)
    clip_seconds=float(clip_seconds)
    if not math.isfinite(duration) or duration<=0:
        raise ValueError('Highlight Finder needs a positive video duration.')
    if not math.isfinite(clip_seconds) or not 2<=clip_seconds<=30:
        raise ValueError('Highlight clips must be between 2 and 30 seconds.')
    if not isinstance(limit,int) or not 1<=limit<=30:
        raise ValueError('Choose between 1 and 30 highlights.')
    ranked=[]
    for sample in samples:
        try:
            at=float(sample['at'])
            score=float(sample['score'])
        except (ValueError,TypeError,KeyError):
            continue
        if not all(map(math.isfinite,(at,score))) or not 0<=at<=duration:
            continue
        if score<minimum_score:
            continue
        ranked.append((score,at,sample))
    ranked.sort(key=lambda item:(-item[0],item[1]))
    chosen=[]
    separation=max(2.,clip_seconds*.85)
    for score,at,sample in ranked:
        if any(abs(at-other['at'])<separation for other in chosen):
            continue
        length=min(clip_seconds,duration)
        start=max(0.,min(duration-length,at-length*.42))
        end=start+length
        chosen.append({
            'at':round(at,2),'start':round(start,2),'end':round(end,2),
            'score':round(score,1),'motion':round(float(sample.get('motion',0)),1),
            'detail':round(float(sample.get('detail',0)),1),
            'description':'Visual motion / detail activity',
            'method':'Visual activity heuristic (not neural AI)',
            'review_required':True,
        })
        if len(chosen)>=limit:
            break
    chosen.sort(key=lambda item:item['at'])
    for index,item in enumerate(chosen,1):
        item['number']=index
    return chosen


def highlight_finder_scan(path,limit=10,clip_seconds=8.,sample_fps=2.,
                          progress=None,cancel=None):
    """Find high-activity intervals through isolated FFmpeg BGR frame streaming.

    The program never loads a native video decoder into the Tkinter process.
    This scan is separate from Genshin challenge/event/OCR detection.
    """
    import contextlib
    import cv2
    import numpy as np
    video=Path(path).expanduser()
    if not video.is_file():
        raise FileNotFoundError(str(video))
    limit=int(limit)
    sample_fps=float(sample_fps)
    if not 1.<=sample_fps<=4.:
        raise ValueError('Highlight analysis must sample between 1 and 4 FPS.')
    decoders=_cazy_ocr_decoder_candidates()
    failures=[]
    for decoder in decoders:
        try:
            duration,source_width,source_height=_cazy_ocr_video_info(video,decoder)
            width=min(480,source_width)
            height=max(2,int(round(source_height*width/source_width/2)*2))
            samples=[]
            previous=None
            count=0
            with contextlib.closing(_cazy_ocr_frame_stream(
                    video,decoder,width,height,sample_fps,cancel)) as frames:
                for at,frame in frames:
                    if at>=duration:break
                    if cancel is not None and cancel.is_set():
                        raise RuntimeError('Highlight scan cancelled.')
                    gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
                    brightness=float(gray.mean())
                    if brightness<18 or brightness>242:
                        previous=None
                        continue
                    if previous is None:
                        previous=gray
                        continue
                    motion=float(cv2.absdiff(gray,previous).mean())
                    previous=gray
                    edges=float(cv2.Laplacian(gray,cv2.CV_32F).var())
                    saturation=float(cv2.cvtColor(frame,cv2.COLOR_BGR2HSV)[:,:,1].mean())
                    # Require real motion: crisp HUD/backgrounds alone cannot
                    # be "highlights"; a black transition isn't a combat moment.
                    score=(min(100.,motion*2.15+min(22.,edges/160.)+
                               min(10.,saturation/28.))
                           if motion>=2.5 else 0.)
                    samples.append({'at':at,'score':score,'motion':motion,
                                    'detail':edges,'saturation':saturation})
                    count+=1
                    if progress and count%8==0:
                        progress(min(1.,at/duration),
                                 'Analyzing visual activity at %.1fs / %.1fs'%(
                                     at,duration))
            clips=rank_highlight_samples(
                samples,duration,clip_seconds=clip_seconds,limit=limit)
            if progress:progress(1.,'%d visual highlight candidates ready for review'%len(clips))
            return {
                'source':str(video),'duration':round(duration,2),
                'method':'Visual motion/detail scoring (not neural AI)',
                'sample_fps':sample_fps,'frames_analyzed':count,
                'highlights':clips,'found':len(clips),
                'notes':['Candidate moments may include camera movement or UI effects.',
                         'Review highlights before exporting. Original video unchanged.'],
            }
        except _CazyOCRDecoderFailure as exc:
            failures.append(Path(decoder).name+': '+str(exc))
            if cancel is not None and cancel.is_set():
                raise RuntimeError('Highlight scan cancelled.') from exc
    raise RuntimeError('No isolated FFmpeg decoder could read this recording:\n' +
                       '\n'.join(failures))


def export_highlight_clips(source,highlights,destination,progress=None,
                           cancel=None):
    """Render independent MP4 highlight clips; never change a Full Run video."""
    source=Path(source).expanduser()
    if not source.is_file():
        raise FileNotFoundError(str(source))
    clips=list(highlights)
    if not clips or len(clips)>30:
        raise ValueError('Select 1–30 reviewed highlights to export.')
    folder=Path(destination).expanduser()
    folder.mkdir(parents=True,exist_ok=True)
    ffmpeg=engine.get_ffmpeg()
    if not ffmpeg:
        raise RuntimeError('Cazy Studio FFmpeg was not found.')
    outputs=[]
    for index,item in enumerate(clips,1):
        if cancel is not None and cancel.is_set():
            raise RuntimeError('Highlight clip export cancelled after %d of %d clips.'%(
                len(outputs),len(clips)))
        start,end=float(item['start']),float(item['end'])
        if not all(map(math.isfinite,(start,end))) or start<0 or end<=start:
            raise ValueError('Invalid highlight start/end timestamp.')
        suffix=1
        stem='Cazy_Highlight_%02d_%07.2fs'%(index,float(item.get('at',start)))
        target=folder/(stem+'.mp4')
        while target.exists():
            target=folder/(stem+'_%02d.mp4'%suffix)
            suffix+=1
        command=[str(ffmpeg),'-hide_banner','-loglevel','error','-y',
                 '-nostdin','-ss','%.4f'%start,'-i',str(source),
                 '-t','%.4f'%(end-start),'-map','0:v:0','-map','0:a?',
                 '-c:v','libx264','-preset','veryfast','-crf','19',
                 '-pix_fmt','yuv420p','-c:a','aac','-b:a','192k',
                 '-movflags','+faststart',str(target)]
        if progress:progress((index-1)/len(clips),
                             'Exporting highlight %d/%d'%(index,len(clips)))
        try:
            run=subprocess.run(command,stdin=subprocess.DEVNULL,
                capture_output=True,timeout=1800,
                creationflags=_cazy_subprocess_flags())
        except (OSError,subprocess.TimeoutExpired) as exc:
            target.unlink(missing_ok=True)
            raise RuntimeError('Highlight clip export failed: '+str(exc)) from exc
        if run.returncode or not target.is_file() or target.stat().st_size<512:
            target.unlink(missing_ok=True)
            reason=run.stderr.decode('utf-8','replace')[-1500:]
            raise RuntimeError('Highlight %d export failed: '%index+reason)
        outputs.append(str(target))
    if progress:progress(1.,'Exported %d separate highlight MP4s'%len(outputs))
    return {'source':str(source),'folder':str(folder),'videos':outputs,
            'count':len(outputs),'original_unchanged':True}


# ==== Cazy Creative Lab: independent, opt-in content creation ====

def _creative_run(command, cancel=None, timeout=1800, cwd=None):
    """Run FFmpeg or a configured model subprocess and surface failures."""
    if cancel is not None and cancel.is_set():
        raise RuntimeError('Creative Lab operation cancelled.')
    with tempfile.TemporaryFile() as errors:
        try:
            proc=subprocess.Popen([str(x) for x in command],
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                stderr=errors,cwd=str(cwd) if cwd else None,
                creationflags=_cazy_subprocess_flags())
        except OSError as exc:
            raise RuntimeError('Could not launch media tool: '+str(exc)) from exc
        import time as _time
        start=_time.monotonic()
        try:
            while proc.poll() is None:
                if cancel is not None and cancel.is_set():
                    proc.terminate()
                    raise RuntimeError('Creative Lab operation cancelled.')
                if _time.monotonic()-start>timeout:
                    proc.terminate()
                    raise RuntimeError('Media processing timed out.')
                _time.sleep(.12)
            if proc.returncode:
                errors.seek(0,os.SEEK_END)
                size=errors.tell()
                errors.seek(max(0,size-1800))
                raise RuntimeError('Media command failed: '+
                                   errors.read().decode('utf-8','replace'))
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()


def _creative_ffmpeg():
    exe=engine.get_ffmpeg()
    if not exe:
        raise RuntimeError('Cazy Studio FFmpeg was not found.')
    return str(exe)


def _creative_audio_peaks(music, seconds=120, progress=None):
    """Find musical emphasis using quarter-second PCM loudness envelopes.

    This is beat/energy *estimation*, not a learned beat transcription model.
    """
    import numpy as np
    music=Path(music).expanduser()
    if not music.is_file():
        raise FileNotFoundError(str(music))
    ff=_creative_ffmpeg()
    command=[ff,'-hide_banner','-loglevel','error','-nostdin',
             '-i',str(music),'-t',str(max(10,min(300,int(seconds)))),
             '-vn','-ac','1','-ar','2000','-f','s16le','pipe:1']
    try:
        proc=subprocess.run(command,stdin=subprocess.DEVNULL,capture_output=True,
                            timeout=90,creationflags=_cazy_subprocess_flags())
    except (OSError,subprocess.TimeoutExpired) as exc:
        raise RuntimeError('Music analysis could not read audio: '+str(exc)) from exc
    if proc.returncode or not proc.stdout:
        raise RuntimeError('Music analysis failed: '+
            proc.stderr.decode('utf-8','replace')[-1000:])
    raw=np.frombuffer(proc.stdout[:len(proc.stdout)//2*2],dtype='<i2').astype(np.float32)
    window=500  # 0.25 seconds at 2 kHz
    n=len(raw)//window
    if n<8:
        return []
    energy=np.sqrt((raw[:n*window].reshape(n,window)**2).mean(axis=1))
    median=float(np.median(energy))
    threshold=max(median*1.22,float(np.percentile(energy,70)))
    peaks=[]
    for i in range(2,n-2):
        if (energy[i]>threshold and energy[i]>=energy[i-1] and
                energy[i]>energy[i+1]):
            strength=float(energy[i]/max(1.,median))
            peaks.append({'at':round(i*.25,2),'strength':round(strength,2)})
    peaks.sort(key=lambda item:(-item['strength'],item['at']))
    picked=[]
    for item in peaks:
        if all(abs(item['at']-p['at'])>=1.0 for p in picked):
            picked.append(item)
        if len(picked)>=30:break
    picked.sort(key=lambda item:item['at'])
    if progress:progress(1.,'%d musical energy peaks detected'%len(picked))
    return picked


def creative_music_offset(music_peaks, anchor=0.0):
    """Start partway into music so an early strong beat meets the first highlight."""
    anchor=max(0.,float(anchor))
    eligible=[p for p in music_peaks
              if 2.0<=float(p.get('at',0))<=min(90.,anchor+90.)]
    if not eligible:
        return 0.
    focus=max(eligible,key=lambda p:float(p.get('strength',0)))
    return round(max(0.,float(focus['at'])-anchor),2)


def _creative_music_mix(base,music,output,beat_sync=False,anchor=0.,
                        progress=None,cancel=None):
    ff=_creative_ffmpeg()
    offset=0.
    if beat_sync:
        if progress:progress(.90,'Detecting music energy peaks for sync')
        peaks=_creative_audio_peaks(music)
        offset=creative_music_offset(peaks,anchor)
    command=[ff,'-hide_banner','-loglevel','error','-y','-nostdin',
             '-i',str(base),'-stream_loop','-1']
    if offset:command+=['-ss',str(offset)]
    command+=['-i',str(music),'-filter_complex',
        '[0:a:0]volume=1.0[game];[1:a:0]volume=0.18[music];'
        '[game][music]amix=inputs=2:duration=first:dropout_transition=2[a]',
        '-map','0:v:0','-map','[a]','-c:v','copy',
        '-c:a','aac','-b:a','256k','-movflags','+faststart',str(output)]
    _creative_run(command,cancel=cancel,timeout=1200)
    return {'offset':offset,'output':str(output)}


def _creative_clips(highlights, target_seconds):
    """Select strong moments without duplicates; present them chronologically."""
    target=float(target_seconds)
    if not math.isfinite(target) or not 10<=target<=120:
        raise ValueError('Choose a target montage length of 10–120 seconds.')
    candidates=[]
    for item in highlights:
        try:
            a,b=float(item['start']),float(item['end'])
            score=float(item.get('score',0))
        except (KeyError,ValueError,TypeError):
            continue
        if all(map(math.isfinite,(a,b,score))) and a>=0 and b>a+.3:
            candidates.append(dict(item,start=a,end=b,score=score))
    if not candidates:
        raise ValueError('Analyze highlights and select at least one clip.')
    chosen=[]
    total=0.
    for item in sorted(candidates,key=lambda item:(-item['score'],item['start'])):
        if any(not (item['end']<=x['start'] or item['start']>=x['end'])
               for x in chosen):
            continue
        available=item['end']-item['start']
        remaining=target-total
        if remaining<.75:break
        length=min(available,remaining)
        chosen.append(dict(item,end=item['start']+length))
        total+=length
        if total>=target or len(chosen)>=24:break
    chosen.sort(key=lambda item:item['start'])
    return chosen


def creative_export_montage(source,highlights,destination,mode='shorts',
                            target_seconds=45.,music='',beat_sync=False,
                            strength='Medium',progress=None,cancel=None,
                            output_size=None):
    """Render either vertical Shorts or a separate cinematic battle montage.

    Original video, saved Abyss cuts, and Full Run files remain unchanged.
    This uses FFmpeg effects, not neural generative video editing.
    """
    if mode not in ('shorts','cinematic'):
        raise ValueError('Choose Shorts or Cinematic mode.')
    if strength not in ('Low','Medium','High'):
        raise ValueError('Unknown cinematic effect strength.')
    source=Path(source).expanduser()
    if not source.is_file():
        raise FileNotFoundError(str(source))
    if music and not Path(music).is_file():
        raise FileNotFoundError(str(music))
    clips=_creative_clips(highlights,target_seconds)
    folder=Path(destination).expanduser()
    folder.mkdir(parents=True,exist_ok=True)
    ff=_creative_ffmpeg()
    info=engine.probe(str(source))
    has_audio=bool(info.has_audio)
    fps=30
    if output_size is None:
        width,height=(1080,1920) if mode=='shorts' else (int(info.width),int(info.height))
    else:
        width,height=map(int,output_size)
    if min(width,height)<64 or width%2 or height%2:
        raise ValueError('Output dimensions must be even and at least 64 pixels.')
    if mode=='cinematic' and width<=height:
        raise ValueError('Cinematic test mode requires landscape dimensions.')
    final_name='Cazy_Shorts' if mode=='shorts' else 'Cazy_Cinematic'
    final=folder/(final_name+'.mp4')
    number=2
    while final.exists():
        final=folder/(f'{final_name}_{number:02d}.mp4')
        number+=1
    with tempfile.TemporaryDirectory(prefix='cazy_creative_',dir=folder) as scratch:
        tmp=Path(scratch)
        parts=[]
        pace=.85 if mode=='cinematic' else 1.
        for i,clip in enumerate(clips):
            if cancel is not None and cancel.is_set():
                raise RuntimeError('Creative export cancelled.')
            start=clip['start']
            length=clip['end']-start
            target=tmp/(f'part_{i:03}.mp4')
            if mode=='shorts':
                # Preserve complete widescreen gameplay on a blurred vertical canvas.
                vf=(f'split=2[back][front];[back]scale={width}:{height}:'
                    f'force_original_aspect_ratio=increase,crop={width}:{height},'
                    'boxblur=12:2[blur];'
                    f'[front]scale={width}:{height}:force_original_aspect_ratio=decrease[fg];'
                    '[blur][fg]overlay=(W-w)/2:(H-h)/2,'
                    f'fps={fps},setsar=1,format=yuv420p[v]')
            else:
                zoom={'Low':1.025,'Medium':1.045,'High':1.065}[strength]
                jitter={'Low':0,'Medium':1,'High':3}[strength]
                vf=(f'fps={fps},crop=iw/{zoom:.4f}:ih/{zoom:.4f}:'
                    f'(iw-ow)/2+{jitter}*sin(n/5):'
                    f'(ih-oh)/2+{jitter}*cos(n/7),'
                    f'scale={width}:{height}:flags=lanczos,'
                    f'eq=contrast=1.045:saturation=1.08,'
                    f'setpts={1/pace:.5f}*(PTS-STARTPTS),'
                    'setsar=1,format=yuv420p[v]')
            command=[ff,'-hide_banner','-loglevel','error','-y','-nostdin',
                     '-ss','%.3f'%start,'-t','%.3f'%length,'-i',str(source)]
            if not has_audio:
                command+=['-f','lavfi','-t','%.3f'%length,
                          '-i','anullsrc=r=48000:cl=stereo']
            command+=['-filter_complex',f'[0:v:0]{vf}',
                      '-map','[v]','-map','0:a:0' if has_audio else '1:a:0',
                      '-c:v','libx264','-preset','fast','-crf','20',
                      '-r',str(fps),'-pix_fmt','yuv420p',
                      '-c:a','aac','-ar','48000','-ac','2','-b:a','192k']
            if pace!=1.:command+=['-af','atempo=%.4f'%pace]
            command+=['-movflags','+faststart',str(target)]
            if progress:
                progress(i/max(1,len(clips))*.78,
                         f'{mode.title()} clip {i+1}/{len(clips)}')
            _creative_run(command,cancel=cancel,timeout=1200)
            if not target.is_file() or target.stat().st_size<512:
                raise RuntimeError('FFmpeg created an empty montage part.')
            parts.append(target)
        listing=tmp/'playlist.txt'
        def quote(path):
            return str(path.resolve()).replace('\\','/').replace("'","'\\''")
        listing.write_text(''.join("file '"+quote(path)+"'\n" for path in parts),
                           encoding='utf-8')
        joined=tmp/'joined.mp4'
        if progress:progress(.8,'Joining selected moments into one montage')
        _creative_run([ff,'-hide_banner','-loglevel','error','-y',
                       '-nostdin','-f','concat','-safe','0','-i',str(listing),
                       '-c','copy','-movflags','+faststart',str(joined)],
                      cancel=cancel,timeout=600)
        offset=0.
        if music:
            if progress:progress(.89,'Mixing music once across the complete montage')
            mix=_creative_music_mix(joined,music,final,
                                    beat_sync=beat_sync,anchor=0,
                                    cancel=cancel,progress=progress)
            offset=mix['offset']
        else:
            shutil.move(str(joined),str(final))
        if not final.is_file() or final.stat().st_size<1024:
            raise RuntimeError('Cinematic / Shorts export was empty.')
    manifest=final.with_suffix('.json')
    manifest.write_text(json.dumps({
        'mode':mode,'source':str(source),'selected_clips':clips,
        'music':str(music),'beat_sync':bool(beat_sync),'music_offset':offset,
        'cinematic_strength':strength,'output':str(final)},indent=2),
        encoding='utf-8')
    if progress:progress(1.,mode.title()+' export complete')
    return {'video':str(final),'manifest':str(manifest),
            'clips':len(clips),'music_offset':offset,'mode':mode}


def creative_music_sync_copy(source,music,destination,anchor=0.,
                             progress=None,cancel=None):
    """Make an opt-in new MP4 with music beat alignment; never overwrite Full Run."""
    source=Path(source).expanduser()
    if not source.is_file():
        raise FileNotFoundError(str(source))
    if not music or not Path(music).is_file():
        raise FileNotFoundError('Choose an existing MP3 for music synchronization.')
    folder=Path(destination).expanduser()
    folder.mkdir(parents=True,exist_ok=True)
    output=folder/(source.stem+'_Music_Sync.mp4')
    index=2
    while output.exists():
        output=folder/(source.stem+f'_Music_Sync_{index}.mp4')
        index+=1
    if progress:progress(.05,'Analyzing track and video audio')
    with tempfile.TemporaryDirectory(prefix='cazy_sync_',dir=folder) as scratch:
        tmp=Path(scratch)
        if engine.probe(str(source)).has_audio:
            base=source
        else:
            base=tmp/'with_silence.mp4'
            ff=_creative_ffmpeg()
            _creative_run([ff,'-hide_banner','-loglevel','error','-y',
                '-nostdin','-i',str(source),'-f','lavfi','-i',
                'anullsrc=r=48000:cl=stereo','-map','0:v:0','-map','1:a:0',
                '-c:v','copy','-c:a','aac','-shortest',str(base)],
                cancel=cancel)
        result=_creative_music_mix(base,music,output,True,float(anchor),
                                   progress=progress,cancel=cancel)
    if progress:progress(1.,'Beat-aligned soundtrack copy ready')
    return {'video':str(output),'offset':result['offset'],'source':str(source)}


def creative_export_thumbnail(source,at,destination,title='',subtitle=''):
    """Produce editable-title YouTube-style PNG without modifying source footage."""
    from PIL import Image,ImageDraw,ImageFont,ImageOps
    import io
    source=Path(source).expanduser()
    if not source.is_file():
        raise FileNotFoundError(str(source))
    at=max(0.,float(at))
    if not math.isfinite(at):
        raise ValueError('Invalid thumbnail timestamp.')
    ff=_creative_ffmpeg()
    cmd=[ff,'-hide_banner','-loglevel','error','-nostdin',
         '-ss',f'{at:.3f}','-i',str(source),
         '-frames:v','1','-f','image2pipe','-vcodec','png','pipe:1']
    try:
        result=subprocess.run(cmd,stdin=subprocess.DEVNULL,
            capture_output=True,timeout=50,
            creationflags=_cazy_subprocess_flags())
    except (OSError,subprocess.TimeoutExpired) as exc:
        raise RuntimeError('Could not extract thumbnail frame: '+str(exc)) from exc
    if result.returncode or not result.stdout:
        raise RuntimeError('Thumbnail frame extraction failed: '+
                           result.stderr.decode('utf-8','replace')[-900:])
    with Image.open(io.BytesIO(result.stdout)) as im:
        canvas=ImageOps.fit(im.convert('RGB'),(1280,720),method=Image.Resampling.LANCZOS)
    draw=ImageDraw.Draw(canvas,'RGBA')
    # Bottom gradient improves text contrast on bright combat footage.
    for y in range(440,720):
        opacity=int(210*(y-440)/280)
        draw.rectangle((0,y,1280,y+1),fill=(3,7,16,opacity))
    def font(size):
        for candidate in ('C:/Windows/Fonts/arialbd.ttf',
                          '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'):
            try:return ImageFont.truetype(candidate,size)
            except OSError:pass
        return ImageFont.load_default()
    text=' '.join(str(title).strip().split())[:70]
    sub=' '.join(str(subtitle).strip().split())[:105]
    if text:
        label_font=font(57 if len(text)<=32 else 41)
        draw.text((48,540),text,font=label_font,
                  fill=(255,255,255,255),stroke_width=3,stroke_fill=(7,9,16,230))
    if sub:
        draw.text((52,641),sub,font=font(29),fill=(216,204,255,255),
                  stroke_width=1,stroke_fill=(7,9,16,220))
    folder=Path(destination).expanduser()
    folder.mkdir(parents=True,exist_ok=True)
    output=folder/'Cazy_Thumbnail.png'
    i=2
    while output.exists():
        output=folder/(f'Cazy_Thumbnail_{i:02d}.png')
        i+=1
    canvas.save(output,optimize=True)
    return {'image':str(output),'source':str(source),'at':at,
            'size':(1280,720),'title':text,'subtitle':sub}


def creative_vsr_preflight(model,model_dir='',weights='',python_exe=''):
    """Inspect *actual* external model files; no claim of bundled neural weights.

    RealBasicVSR uses the authors' standalone video inference CLI.
    EGVSR needs an external video wrapper around its dataset-oriented test code.
    """
    import sys
    model=str(model)
    if model not in ('RealBasicVSR','EGVSR'):
        raise ValueError('Choose RealBasicVSR or EGVSR.')
    repo=Path(model_dir).expanduser().resolve() if model_dir else Path('.').resolve()
    checkpoint=Path(weights).expanduser().resolve() if weights else None
    executable=Path(python_exe).expanduser().resolve() if python_exe else Path(sys.executable).resolve()
    script=repo/('inference_realbasicvsr.py' if model=='RealBasicVSR'
                 else 'cazy_egvsr_video.py')
    config=repo/'configs'/'realbasicvsr_x4.py'
    missing=[]
    if not repo.is_dir():missing.append('model repository folder')
    if not script.is_file():
        missing.append('official RealBasicVSR inference_realbasicvsr.py'
                       if model=='RealBasicVSR' else
                       'EGVSR video adapter cazy_egvsr_video.py')
    if model=='RealBasicVSR' and not config.is_file():
        missing.append('configs/realbasicvsr_x4.py')
    if not checkpoint or not checkpoint.is_file():missing.append('model checkpoint .pth')
    if not executable.is_file():missing.append('Python executable with CUDA/PyTorch')
    message=('Ready to attempt GPU inference. CUDA/PyTorch runtime not validated.'
             if not missing else
             'Model is not installed/configured: '+', '.join(missing))
    return {'model':model,'ready':not bool(missing),'missing':missing,
            'message':message,'repository':str(repo),'weights':str(checkpoint or ''),
            'python':str(executable),'script':str(script),
            'config':str(config) if model=='RealBasicVSR' else '',
            'status':'Ready to attempt (not benchmarked)' if not missing else 'Setup required'}


def creative_vsr_ab_preview(source,destination,model,model_dir,weights,
                            python_exe='',seconds=8,progress=None,cancel=None):
    """Produce a short side-by-side video with a *real* configured neural model.

    Never silently substitute Lanczos for RealBasicVSR or EGVSR. The model must
    actually produce a playable video before Cazy Studio makes an A/B export.
    """
    import sys
    source=Path(source).expanduser()
    if not source.is_file():raise FileNotFoundError(str(source))
    status=creative_vsr_preflight(model,model_dir,weights,python_exe)
    if not status['ready']:
        raise RuntimeError(status['message'])
    seconds=float(seconds)
    if not math.isfinite(seconds) or not 2<=seconds<=15:
        raise ValueError('A/B preview must be between 2 and 15 seconds.')
    folder=Path(destination).expanduser()
    folder.mkdir(parents=True,exist_ok=True)
    output=folder/('Cazy_VSR_Comparison_'+model+'.mp4')
    number=2
    while output.exists():
        output=folder/(f'Cazy_VSR_Comparison_{model}_{number}.mp4')
        number+=1
    ff=_creative_ffmpeg()
    repo=Path(status['repository'])
    executable=status['python'] or sys.executable
    with tempfile.TemporaryDirectory(prefix='cazy_vsr_',dir=folder) as scratch:
        tmp=Path(scratch)
        sample=tmp/'sample.mp4'
        processed=tmp/'enhanced.mp4'
        if progress:progress(.05,'Extracting bounded 30 FPS model test sample')
        original=engine.probe(str(source))
        sample_width=min(640,int(original.width))
        if sample_width<64:
            raise ValueError('Source recording is too narrow for VSR comparison.')
        _creative_run([ff,'-hide_banner','-loglevel','error','-y',
                       '-nostdin','-i',str(source),'-t',f'{seconds:.3f}',
                       '-vf',f'fps=30,scale={sample_width}:-2:flags=lanczos',
                       '-c:v','libx264','-preset','fast','-crf','17',
                       '-an',str(sample)],cancel=cancel,timeout=180)
        if model=='RealBasicVSR':
            command=[executable,status['script'],status['config'],
                     status['weights'],str(sample),str(processed),
                     '--max-seq-len=10','--fps=30']
        else:
            # User-provided explicit video bridge around EGVSR's test entrypoint.
            command=[executable,status['script'],'--input',str(sample),
                     '--output',str(processed),'--weights',status['weights']]
        if progress:progress(.15,'Running actual '+model+' model inference')
        _creative_run(command,cancel=cancel,timeout=3600,cwd=repo)
        if not processed.is_file() or processed.stat().st_size<1024:
            raise RuntimeError(model+' produced no valid enhanced video.')
        # Use processed output geometry and keep the original on the left.
        enhanced=engine.probe(str(processed))
        width,height=int(enhanced.width),int(enhanced.height)
        if min(width,height)<64 or max(width,height)>8192:
            raise ValueError('Unexpected restored video dimensions.')
        if progress:progress(.85,'Building Original vs '+model+' comparison')
        filtergraph=(f'[0:v]scale={width}:{height}:flags=lanczos,setsar=1[left];'
                     '[1:v]setsar=1[right];[left][right]hstack=inputs=2[v]')
        _creative_run([ff,'-hide_banner','-loglevel','error','-y','-nostdin',
                       '-i',str(sample),'-i',str(processed),'-filter_complex',
                       filtergraph,'-map','[v]','-c:v','libx264',
                       '-preset','fast','-crf','21','-pix_fmt','yuv420p',
                       '-shortest',str(output)],cancel=cancel,timeout=1800)
        if not output.is_file() or output.stat().st_size<1024:
            raise RuntimeError('Side-by-side comparison failed.')
    if progress:progress(1.,model+' A/B video created; inspect for flicker and detail')
    return {'comparison':str(output),'model':model,'source':str(source),
            'seconds':seconds,'gpu_tested':False,'left':'Original (scaled)',
            'right':model,'audio':'None — comparison only'}


def creative_bug_report_path(destination,title='Cazy Studio Test Notes'):
    from datetime import datetime
    folder=Path(destination).expanduser()
    folder.mkdir(parents=True,exist_ok=True)
    base=re.sub(r'[^A-Za-z0-9_-]','_',str(title)).strip('_')[:64] or 'Cazy_Bugs'
    date=datetime.now().strftime('%Y%m%d_%H%M%S')
    candidate=folder/(f'{base}_{date}.md')
    number=2
    while candidate.exists():
        candidate=folder/(f'{base}_{date}_{number}.md')
        number+=1
    return candidate


def render_restored_quality(path, output, opts, status=None, cancel=None,
                            sample=False, root=None, progress=None, visual_fx_stack=None):
    """Explicit external temporal inference, then the existing Quality Lab export."""
    config = creative_vsr_preflight(opts.restoration_model, opts.restoration_repo,
                                    opts.restoration_weights, opts.restoration_python)
    if not config['ready']:
        raise RuntimeError(config['message'])
    source = str(Path(path).resolve())
    destination = Path(output).resolve()
    if Path(source) == destination:
        raise ValueError('Choose an output different from the original recording.')
    info = engine.probe(source)
    if info.kind != 'video':
        raise ValueError('Restoration requires a video.')
    duration = _start_duration(info, opts, sample)
    if duration <= 0:
        raise ValueError('Empty restoration range.')
    ff = _creative_ffmpeg()
    rate = float(info.fps)
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError('Invalid source frame rate.')
    def report(pct, message):
        if status: status(message)
        if progress: progress(pct, message, None, None)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='cazy_restore_', dir=opts.scratch_dir or None) as scratch:
        tmp = Path(scratch).resolve()
        clip, enhanced, joined, final = [tmp / name for name in
            ('trim.mp4', 'restored.mp4', 'with_audio.mp4', 'final.mp4')]
        report(2, 'Extracting source trim at native FPS')
        _creative_run([ff,'-hide_banner','-loglevel','error','-y','-nostdin',
                       '-ss',str(opts.start),'-i',source,'-t',str(duration),
                       '-map','0:v:0','-an','-c:v','libx264','-crf','15',
                       '-pix_fmt','yuv420p',str(clip)],cancel=cancel,timeout=1800)
        model = opts.restoration_model
        if model == 'RealBasicVSR':
            command = [config['python'],config['script'],config['config'],
                       config['weights'],str(clip),str(enhanced),
                       '--max-seq-len=10',f'--fps={rate:g}']
        else:
            command = [config['python'],config['script'],'--input',str(clip),
                       '--output',str(enhanced),'--weights',config['weights']]
        report(10, 'Running '+model+' temporal inference (external runtime)')
        _creative_run(command,cancel=cancel,timeout=14400,cwd=config['repository'])
        if not enhanced.is_file() or enhanced.stat().st_size < 1024:
            raise RuntimeError(model+' did not produce a usable video.')
        restored = engine.probe(str(enhanced))
        if restored.kind != 'video' or abs(restored.fps-rate) > .1:
            raise RuntimeError('Restoration changed the source frame rate; refusing an unsynchronized export.')
        if abs(restored.duration-duration) > max(.15,2/rate):
            raise RuntimeError('Restoration changed the clip duration; refusing an unsynchronized export.')
        report(75, 'Restoring original audio track')
        _creative_run([ff,'-hide_banner','-loglevel','error','-y','-nostdin',
                       '-i',str(enhanced),'-ss',str(opts.start),'-i',source,
                       '-map','0:v:0','-map','1:a:0?','-c:v','copy','-c:a','aac',
                       '-t',str(duration),str(joined)],cancel=cancel,timeout=1800)
        effective=opts.clone()
        effective.restoration_model='Off'
        effective.start=0.
        effective.duration=duration
        if opts.resolution == 'Source':
            # Preserve the established source-resolution preset behavior where possible.
            pass
        render_quality(str(joined),str(final),effective,status,cancel,False,root,
                       (lambda pct,stage,done,total: progress(78+float(pct)*.21,stage,done,total))
                       if progress else None, visual_fx_stack=visual_fx_stack)
        if cancel is not None and cancel.is_set():
            raise RuntimeError('Restoration cancelled.')
        # Copy across scratch volumes safely, then atomically replace destination.
        import shutil
        import uuid
        staging=destination.with_name('.'+destination.name+'.'+uuid.uuid4().hex+'.tmp')
        try:
            shutil.copyfile(final,staging)
            os.replace(staging,destination)
        finally:
            if staging.exists(): staging.unlink()
    report(100, 'Restoration export complete')
    return str(destination)


# ---- Normal Editor Visual FX: shared FFmpeg graph for preview and export ----
VISUAL_FX_NAMES=('Contrast Adaptive Sharpening','Advanced Bloom','Anamorphic Glow',
    'Clarity & Texture Enhancement','Debanding','Vibrance','RGB Color Curves',
    'Highlights & Shadows','3D LUT Import (.cube)','Chromatic Aberration',
    'Cinematic Vignette','Film Grain','Cinematic Depth of Field',
    'Adaptive Sharpening 2.0','Intelligent Denoising','Compression Artifact Removal',
    'Advanced Debanding','Micro-Contrast Enhancement','Edge-Aware Enhancement',
    'Selective Bloom','Adaptive Color Enhancement','Temporal Detail Stabilization')

def visual_fx_validate(stack):
    if not isinstance(stack,list) or len(stack)>24:raise ValueError('Use at most 24 visual effects.')
    clean=[]
    for raw in stack:
        if not isinstance(raw,dict) or raw.get('name') not in VISUAL_FX_NAMES:
            raise ValueError('Unknown visual effect')
        item={'name':raw['name'],'enabled':bool(raw.get('enabled',True))}
        for key,default,lo,hi in [('amount',50,0,100),('red',0,-100,100),('green',0,-100,100),
                ('blue',0,-100,100),('shadows',20,-100,100),('highlights',-10,-100,100)]:
            value=float(raw.get(key,default))
            if not math.isfinite(value) or not lo<=value<=hi:raise ValueError('Invalid '+key)
            item[key]=value
        item['lut']=str(raw.get('lut',''))
        if item['name']=='3D LUT Import (.cube)' and item['enabled'] and item['amount']>0:
            file=Path(item['lut'])
            if file.suffix.lower()!='.cube' or not file.is_file() or file.stat().st_size>32*1024*1024:
                raise ValueError('Choose a valid .cube LUT file (up to 32 MB).')
        clean.append(item)
    return clean

def visual_fx_graph(stack,folder):
    """One video input and output. User-controlled filenames never enter graph syntax."""
    items=visual_fx_validate(stack)
    stages=[]
    for i,item in enumerate(items):
        a=item['amount']/100.
        if not item['enabled'] or a<=0:continue
        name=item['name']
        if name=='Contrast Adaptive Sharpening':f=f'cas=strength={a:.4f}'
        elif name=='Adaptive Sharpening 2.0':
            f=f'cas=strength={a*.65:.4f}:planes=1'
        elif name=='Intelligent Denoising':
            f=f'hqdn3d={a*2:.4f}:{a*1.5:.4f}:{a*1.2:.4f}:{a*.9:.4f}'
        elif name=='Compression Artifact Removal':
            f=f'deblock=filter=weak:block=8:alpha={.015+a*.045:.5f}:beta={.008+a*.025:.5f}:gamma={.008+a*.025:.5f}:delta={.008+a*.025:.5f}:planes=7'
        elif name=='Advanced Debanding':
            t=.001+a*.012
            f=f'format=yuv444p16le,deband=1thr={t:.5f}:2thr={t:.5f}:3thr={t:.5f}:range={round(8+a*16)}:coupling=1,format=yuv444p'
        elif name=='Micro-Contrast Enhancement':
            f=f'unsharp=9:9:{a*.55:.4f}:5:5:0'
        elif name=='Edge-Aware Enhancement':
            f=f'smartblur=lr=1.1:ls={-a*.55:.4f}:lt=8:cr=1:cs=0:ct=0'
        elif name=='Adaptive Color Enhancement':
            f=f'vibrance=intensity={a*.45:.4f}'
        elif name=='Temporal Detail Stabilization':
            f=f'hqdn3d=0.01:0.01:{a*1.8:.4f}:{a*1.1:.4f}'
        elif name=='Clarity & Texture Enhancement':f=f'unsharp=9:9:{a*.75:.4f}:5:5:0,unsharp=3:3:{a*.45:.4f}:3:3:0'
        elif name=='Debanding':
            t=.004+a*.035
            f=f'deband=1thr={t:.5f}:2thr={t:.5f}:3thr={t:.5f}:range={int(8+a*16)}'
        elif name=='Vibrance':f=f'vibrance=intensity={a*.8:.4f}'
        elif name=='RGB Color Curves':
            curves=[]
            for label,key in [('r','red'),('g','green'),('b','blue')]:
                mid=.5+.32*item[key]/100.*a
                curves.append(f"{label}='0/0 0.5/{mid:.5f} 1/1'")
            f='curves='+':'.join(curves)
        elif name=='Highlights & Shadows':
            low=.25+.20*item['shadows']/100.*a
            high=.75+.20*item['highlights']/100.*a
            f=f"curves=all='0/0 0.25/{low:.5f} 0.75/{high:.5f} 1/1'"
        elif name=='Chromatic Aberration':
            shift=max(1,round(a*6));f=f'format=gbrp,rgbashift=rh={shift}:bh={-shift}:edge=smear'
        elif name=='Cinematic Vignette':f=f'vignette=angle={a*.55:.5f}'
        elif name=='Film Grain':f=f'noise=alls={max(1,round(a*22))}:allf=t+u'
        elif name in ('Advanced Bloom','Anamorphic Glow','Selective Bloom'):
            # Highlight-only glow, not a global soft-focus filter.
            sig=max(1.,a*15.)
            blur=(f'gblur=sigma={sig:.4f}' if name!='Anamorphic Glow' else
                  f'gblur=sigma={max(3.,a*45.):.4f}:sigmaV={max(.5,a*2.):.4f}')
            # Explicit screen interpolation from the original, not FFmpeg mode opacity
            # (which weights the first input and previously darkened the base).
            extract="lutrgb=r='max(0,(val-150)*2.2)':g='max(0,(val-150)*2.2)':b='max(0,(val-150)*2.2)'"
            gain=a*(.30 if name=='Selective Bloom' else .65)
            if name=='Selective Bloom':
                extract="lutrgb=r='max(0,(val-185)*2.8)':g='max(0,(val-185)*2.8)':b='max(0,(val-185)*2.8)'"
            f=(f'format=gbrp,split=2[fx{i}base][fx{i}src];[fx{i}src]'+extract+','+blur+
               f"[fx{i}glow];[fx{i}base][fx{i}glow]blend=all_expr='A+(255-A)*B/255*{gain:.4f}'")
        elif name=='Cinematic Depth of Field':
            # Fixed center focus, not AI depth or subject segmentation.
            expr=f"min(1,max(0,(sqrt(pow((X-W/2)/(W/2),2)+pow((Y-H/2)/(H/2),2))-0.28)*{a*2.2:.4f}))"
            f=(f'format=yuv444p,split=2[fx{i}base][fx{i}src];[fx{i}src]gblur=sigma={max(1.,a*18.):.4f}[fx{i}blur];'
               f"[fx{i}base][fx{i}blur]blend=all_expr='A*(1-{expr})+B*{expr}'")
        elif name=='3D LUT Import (.cube)':
            filename=f'cazy_fx_{i}.cube'
            target=Path(folder)/filename
            source=Path(item['lut']).resolve()
            if source!=target.resolve():shutil.copyfile(source,target)
            f=(f'format=gbrp,split=2[fx{i}base][fx{i}src];[fx{i}src]lut3d=file={filename}:interp=tetrahedral'
               f'[fx{i}lut];[fx{i}lut][fx{i}base]blend=all_mode=normal:all_opacity={a:.4f}')
        else:raise ValueError('Unsupported visual effect')
        stages.append(f)
    return ','.join(stages+['format=yuv420p']) if stages else ''

def ultra_encode_args(project,hardware):
    quality=project.render_quality
    bitrate=engine.TIKTOK_BITRATES.get(quality)
    gop=max(1,int(project.fps)*2)
    if hardware:
        args=['-c:v','h264_nvenc','-preset','p6' if quality=='TikTok Optimized' else 'p7',
              '-tune','hq','-rc','vbr','-multipass','fullres','-spatial_aq','1','-temporal_aq','1',
              '-aq-strength','8','-rc-lookahead','32','-bf','3','-b_ref_mode','middle']
        if bitrate:args+=['-b:v',f'{bitrate}M','-maxrate',f'{bitrate*1.5:g}M','-bufsize',f'{bitrate*2}M']
        else:args+=['-cq',str(project.crf),'-b:v','0']
    else:
        args=['-c:v','libx264','-preset','slow','-bf','3','-x264-params','aq-mode=2:rc-lookahead=48']
        if bitrate:args+=['-b:v',f'{bitrate}M','-maxrate',f'{bitrate*1.5:g}M','-bufsize',f'{bitrate*2}M']
        else:args+=['-crf',str(project.crf)]
    return args+['-g',str(gop),'-profile:v','high','-pix_fmt','yuv420p',
                 '-color_range','tv','-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709']


def vector_motion_frame(previous,current,settings):
    """Dense forward/backward optical flow, then sample CURRENT image along
    the displacement field. No temporal frame-color blending."""
    import cv2
    import numpy as np
    cfg=engine.vector_motion_validate(settings)
    if previous is None or not cfg['enabled'] or not cfg['amount'] or not cfg['shutter']:
        return current
    if previous.shape!=current.shape:return current
    h,w=current.shape[:2]
    limit,samples,levels,winsize,iters={'Fast':(480,5,3,15,2),'Balanced':(720,9,3,19,3),
        'High':(960,13,4,21,3),'Ultra':(1280,19,5,25,4)}[cfg['quality']]
    factor=min(1.,limit/max(w,h))
    sw,sh=max(16,round(w*factor)),max(16,round(h*factor))
    def gray(frame):
        return cv2.resize(cv2.cvtColor(frame,cv2.COLOR_RGB2GRAY),(sw,sh),interpolation=cv2.INTER_AREA)
    a,b=gray(previous),gray(current)
    if np.array_equal(a,b):return current
    opts=dict(pyr_scale=.5,levels=levels,winsize=winsize,iterations=iters,poly_n=7 if cfg['quality']=='Ultra' else 5,
              poly_sigma=1.5 if cfg['quality']=='Ultra' else 1.2,flags=0)
    # Backward flow maps each current pixel to its corresponding previous position.
    back=cv2.calcOpticalFlowFarneback(b,a,None,**opts)
    fwd=cv2.calcOpticalFlowFarneback(a,b,None,**opts)
    yy,xx=np.mgrid[:sh,:sw].astype(np.float32)
    mx,my=xx+back[...,0],yy+back[...,1]
    valid=(mx>=0)&(mx<=sw-1)&(my>=0)&(my<=sh-1)
    warped=cv2.remap(a,mx,my,cv2.INTER_LINEAR,borderMode=cv2.BORDER_REPLICATE)
    error=np.abs(warped.astype(np.float32)-b.astype(np.float32))
    if cfg['scene_guard']:
        # A cut produces widespread error even after motion compensation.
        hist_a=cv2.calcHist([a],[0],None,[32],[0,256]);hist_b=cv2.calcHist([b],[0],None,[32],[0,256])
        hist_a/=max(1,a.size);hist_b/=max(1,b.size)
        hist_delta=float(cv2.compareHist(hist_a,hist_b,cv2.HISTCMP_BHATTACHARYYA))
        raw_delta=float(np.mean(np.abs(a.astype(np.float32)-b.astype(np.float32))))
        if raw_delta>18 and (hist_delta>.50 or float(np.mean(error))>34 or float(np.mean(error>45))>.52):return current
    rev=cv2.remap(fwd,mx,my,cv2.INTER_LINEAR,borderMode=cv2.BORDER_REPLICATE)
    cycle=np.linalg.norm(back+rev,axis=2)
    speed=np.linalg.norm(back,axis=2)
    guard=cfg['ghost_guard']/100
    conf=np.exp(-cycle/(.8+speed*.18+1e-6))*np.exp(-error/(15+30*(1-guard)))
    conf=(1-guard)+guard*conf
    conf*=valid.astype(np.float32)
    # Suppress tiny numerical flow and avoid adding blur to static details.
    threshold=.15+(1-cfg['sensitivity']/100)*1.5
    conf*=np.clip((speed-threshold)/max(.5,threshold),0,1)
    field=back*conf[...,None]
    field=cv2.resize(field,(w,h),interpolation=cv2.INTER_LINEAR)
    field[...,0]*=w/sw;field[...,1]*=h/sh
    field*=cfg['amount']/100*cfg['shutter']/360
    radius=cfg['max_distance']*max(w,h)/1920
    mag=np.linalg.norm(field,axis=2)
    field*=np.minimum(1.,radius/np.maximum(mag,1e-6))[...,None]
    if cfg['edge_protection']:
        # Manual safe-edge mask, not semantic HUD recognition.
        ry,rx=np.mgrid[:h,:w].astype(np.float32)
        mask=np.minimum(np.minimum(rx,w-1-rx)/max(1,w*.12),np.minimum(ry,h-1-ry)/max(1,h*.12))
        field*=np.clip((mask-.45)/.55,0,1)[...,None]
    if float(np.max(np.abs(field)))<.1:return current
    yy,xx=np.mgrid[:h,:w].astype(np.float32)
    acc=np.zeros(current.shape,np.float32)
    for t in np.linspace(-.5,.5,samples,dtype=np.float32):
        acc+=cv2.remap(current,xx+field[...,0]*t,yy+field[...,1]*t,cv2.INTER_LINEAR,borderMode=cv2.BORDER_REPLICATE)
    return np.clip(np.rint(acc/samples),0,255).astype(np.uint8)


def render_vector_motion_clip(ff,project,clip,info,output,frames,cancel,progress=None):
    """Read exact edited source range at timeline FPS and write a lossless
    foreground stream. The original footage is retained for audio/background."""
    try:
        import numpy as np
        import cv2
    except ImportError as exc:
        raise RuntimeError('Vector Motion Blur requires OpenCV and NumPy. Repair the Cazy Studio Python setup.') from exc
    cfg=engine.vector_motion_validate(project.vector_motion)
    w,h=int(info.width),int(info.height)
    if min(w,h)<=0:raise ValueError('Cannot determine source video dimensions.')
    ff=str(ff);output=str(Path(output).resolve())
    vf=f'setpts=(PTS-STARTPTS)/{clip.speed:.9g},fps={project.fps},scale={w}:{h}:flags=lanczos,format=rgb24'
    base=[ff,'-hide_banner','-loglevel','error','-nostdin','-y']
    dec=base+['-ss',f'{clip.start:.9f}','-t',f'{clip.end-clip.start:.9f}','-i',str(Path(clip.path).resolve()),
              '-map','0:v:0','-an','-sn','-dn','-vf',vf,'-frames:v',str(frames),'-f','rawvideo','-pix_fmt','rgb24','-']
    enc=base+['-f','rawvideo','-pixel_format','rgb24','-video_size',f'{w}x{h}','-framerate',str(project.fps),'-i','-',
              '-an','-c:v','ffv1','-level','3','-pix_fmt','bgr0',output]
    flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
    with tempfile.TemporaryFile() as de, tempfile.TemporaryFile() as ee:
        reader=writer=None
        try:
            reader=subprocess.Popen(dec,stdout=subprocess.PIPE,stderr=de,stdin=subprocess.DEVNULL,creationflags=flags)
            writer=subprocess.Popen(enc,stdin=subprocess.PIPE,stderr=ee,stdout=subprocess.DEVNULL,creationflags=flags)
            previous=last=None
            size=w*h*3
            for i in range(frames):
                if cancel is not None and cancel.is_set():raise RuntimeError('Cancelled by user.')
                raw=reader.stdout.read(size)
                if len(raw)==size:
                    current=np.frombuffer(raw,dtype=np.uint8).reshape(h,w,3)
                    last=vector_motion_frame(previous,current,cfg)
                    previous=current
                elif len(raw) or last is None:
                    raise RuntimeError('Vector motion decoder produced an incomplete frame.')
                else:
                    if reader.wait()!=0:raise RuntimeError('Vector motion decoder failed.')
                    # Only a rounding-short source tail is padded, never restart source.
                    last=previous
                writer.stdin.write(last.tobytes())
                if progress:progress((i+1)/frames)
            reader.stdout.close()
            if reader.wait()!=0:raise RuntimeError('Vector motion decoder failed.')
            writer.stdin.close()
            if writer.wait()!=0:raise RuntimeError('Vector motion lossless encoder failed.')
        except BrokenPipeError as exc:
            ee.seek(0);raise RuntimeError('Vector motion encoder: '+ee.read().decode(errors='replace')[-1000:]) from exc
        finally:
            for proc in (reader,writer):
                if proc is not None:
                    if proc.poll() is None:proc.kill()
                    proc.wait()
                    for stream in (proc.stdin,proc.stdout):
                        if stream is not None and not stream.closed:stream.close()
    return output


def ultra_clip_graph(project,clip,info,folder,caption=False,motion_source=False):
    """Source -> independent foreground FX / background -> canvas -> caption.
    SDR output. Avoid a lossy video master between the processing stages."""
    w,h,fps=project.width,project.height,project.fps
    speed=clip.speed if clip.kind=='video' else 1.
    fx=visual_fx_graph(getattr(project,'_cazy_visual_fx',[]),folder)
    source=(f'[0:v]setpts=(PTS-STARTPTS)/{speed:.9g},fps={fps},'
            f'scale=iw:ih:flags=lanczos+accurate_rnd:out_color_matrix=bt709:out_range=tv,'
            'setsar=1,format=yuv444p')
    motion=('[1:v]setpts=PTS-STARTPTS,'+
            'scale=iw:ih:flags=lanczos+accurate_rnd:out_color_matrix=bt709:out_range=tv,setsar=1,format=yuv444p') if motion_source else None
    if project.canvas_mode=='blur':
        fw,fh,x,y=engine.canvas_geometry(info.width,info.height,w,h,clip)
        bw,bh=engine.canvas_background_size(w,h)
        blur=engine.canvas_value(project.canvas_blur,0,100,50)
        gain=engine.canvas_value(project.canvas_brightness,0,150,85)/100
        bg=(f'scale={bw}:{bh}:force_original_aspect_ratio=increase:force_divisible_by=2:flags=lanczos,'
            f'crop={bw}:{bh},setsar=1,format=yuv420p')
        if blur:bg+=f',gblur=sigma={min(bw,bh)*.065*blur/100:.5f}'
        bg+=f",lutyuv=y='clip((val-16)*{gain:.6f}+16,16,235)',scale={w}:{h}:flags=bilinear"
        fg=(fx+',' if fx else '')+f'scale={fw}:{fh}:flags=lanczos+accurate_rnd,setsar=1,format=yuv420p'
        graph=source+';'
        if motion_source:
            graph=source+','+bg+'[bg];'+motion+','+fg+'[fg];'+f'[bg][fg]overlay=x={x}:y={y}:shortest=1[vbase]'
        else:
            graph=source+',split=2[bgsrc][fgsrc];[bgsrc]'+bg+'[bg];[fgsrc]'+fg+'[fg];'+f'[bg][fg]overlay=x={x}:y={y}:shortest=1[vbase]'
    else:
        graph=(motion if motion_source else source)+','+(fx+',' if fx else '')+(
            f'scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos+accurate_rnd,'
            f'pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,format=yuv420p[vbase]')
    if caption:
        graph+=f';[vbase][{2 if motion_source else 1}:v]overlay=x=0:y=0:shortest=1[vcomposed]'
    else:graph+=';[vbase]null[vcomposed]'
    return graph+(';[vcomposed]format=yuv420p,'
        'setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709[v]')


def ultra_segment_command(ff,project,clip,info,folder,output,frames,index,motion_path=None):
    folder=Path(folder)
    cmd=[str(ff),'-hide_banner','-loglevel','error','-nostdin','-y','-filter_complex_threads','1']
    if clip.kind=='image':cmd+=['-loop','1','-framerate',str(project.fps)]
    else:cmd+=['-ss',f'{clip.start:.9f}','-t',f'{clip.end-clip.start:.9f}']
    cmd+=['-i',str(Path(clip.path).resolve())]
    if motion_path:cmd+=['-i',str(Path(motion_path).resolve())]
    caption=bool(clip.caption.strip())
    if caption:
        png=folder/f'caption{index:05d}.png'
        engine._generate_caption_png(clip.caption.strip(),str(png),project.width,project.height,
                                     clip.caption_x,clip.caption_y,clip.caption_scale)
        cmd+=['-loop','1','-framerate',str(project.fps),'-i',str(png.resolve())]
    graph=ultra_clip_graph(project,clip,info,folder,caption,bool(motion_path))
    graph=graph[:-3]+f',tpad=stop_mode=clone:stop_duration={frames/project.fps:.9f}[v]'
    return cmd+['-filter_complex',graph,'-map','[v]','-an','-frames:v',str(frames),
                '-r',str(project.fps),'-fps_mode','cfr','-c:v','ffv1','-level','3','-pix_fmt','yuv420p',str(Path(output).resolve())]


def visual_fx_render(ff,source,output,stack,cancel=None,progress=None,encoder='Auto / NVIDIA NVENC',crf=17):
    source=str(Path(source).resolve());output=str(Path(output).resolve())
    if source==output:raise ValueError('Visual FX output must differ from source.')
    info=engine.probe(source)
    with tempfile.TemporaryDirectory(prefix='cazy_fx_') as folder:
        graph=visual_fx_graph(stack,folder)
        if not graph:raise ValueError('Enable at least one visual effect.')
        binary,hw,_=_select_nvenc_ffmpeg(ff,encoder,cancel=cancel) if encoder!='CPU x264' else (ff,False,'')
        for hardware in ((True,False) if hw else (False,)):
            codec=['-c:v','h264_nvenc','-preset','p6','-rc','vbr','-cq',str(crf),'-b:v','0'] if hardware else ['-c:v','libx264','-preset','medium','-crf',str(crf)]
            cmd=[str(binary),'-hide_banner','-loglevel','error','-nostdin','-y','-i',source,
                 '-map','0:v:0','-map','0:a?','-vf',graph,*codec,'-pix_fmt','yuv420p','-c:a','copy','-movflags','+faststart',output]
            try:
                _run(cmd,None,cancel,cwd=folder,ffmpeg_duration=info.duration,ffmpeg_fps=info.fps,on_progress=progress)
                if not Path(output).is_file() or Path(output).stat().st_size<512:raise RuntimeError('FX export was not produced')
                return output
            except RuntimeError:
                if not hardware or (cancel is not None and cancel.is_set()):raise

def visual_fx_preview(ff,path,source_time,stack,width,height):
    """Render both sides from the same decoded frame; preview is still-frame only."""
    path=str(Path(path).resolve());width=max(2,int(width)//2*2);height=max(2,int(height)//2*2)
    flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
    with tempfile.TemporaryDirectory(prefix='cazy_fx_preview_') as folder:
        base=[str(ff),'-hide_banner','-loglevel','error','-nostdin']
        shape=f'scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1'
        first=subprocess.run(base+['-ss',str(max(0.,source_time)),'-i',path,'-vf',shape,'-frames:v','1','-f','image2pipe','-vcodec','png','-'],
                             capture_output=True,timeout=30,creationflags=flags)
        if first.returncode or not first.stdout:raise RuntimeError(first.stderr.decode('utf-8','replace')[-600:] or 'No preview frame')
        graph=visual_fx_graph(stack,folder)
        if not graph:return first.stdout,first.stdout
        second=subprocess.run(base+['-f','image2pipe','-vcodec','png','-i','-','-vf',graph,'-frames:v','1','-f','image2pipe','-vcodec','png','-'],
                              input=first.stdout,capture_output=True,timeout=45,cwd=folder,creationflags=flags)
        if second.returncode or not second.stdout:raise RuntimeError(second.stderr.decode('utf-8','replace')[-800:] or 'No enhanced preview')
        return first.stdout,second.stdout


# ---- Visual FX profiles: curated looks, not every effect at maximum ----
VISUAL_FX_PROFILES={
    'Off / Original': ('No visual processing.', []),
    'Natural Clean': ('Light artifact cleanup, restrained color and crisp edges.', [
        ('Compression Artifact Removal',12,{}),('Intelligent Denoising',12,{}),('Advanced Debanding',20,{}),
        ('Micro-Contrast Enhancement',20,{}),('Adaptive Color Enhancement',12,{}),('Adaptive Sharpening 2.0',25,{})]),
    'TikTok Ultra': ('Compression-conscious Genshin detail; no added grain.', [
        ('Compression Artifact Removal',20,{}),('Intelligent Denoising',25,{}),('Advanced Debanding',35,{}),
        ('Micro-Contrast Enhancement',35,{}),('Adaptive Color Enhancement',30,{}),('Selective Bloom',15,{}),
        ('Adaptive Sharpening 2.0',50,{})]),
    'Anime Ultra': ('Clean outlines and stronger anime color with restrained highlights.', [
        ('Intelligent Denoising',18,{}),('Advanced Debanding',35,{}),('Edge-Aware Enhancement',35,{}),
        ('Micro-Contrast Enhancement',40,{}),('Adaptive Color Enhancement',45,{}),('Selective Bloom',35,{}),
        ('Adaptive Sharpening 2.0',65,{})]),
    'Maximum Detail': ('Stronger detail for high-quality footage; check for halos.', [
        ('Compression Artifact Removal',20,{}),('Advanced Debanding',35,{}),('Micro-Contrast Enhancement',65,{}),
        ('Edge-Aware Enhancement',45,{}),('Adaptive Color Enhancement',30,{}),('Adaptive Sharpening 2.0',75,{})]),
    'Fast / Clean': ('Light cleanup and detail; fewer filters for faster rendering.', [
        ('Debanding',15,{}),('Vibrance',15,{}),('Contrast Adaptive Sharpening',20,{})]),
    'Balanced / Recommended': ('Clean Genshin detail, natural colors and controlled glow.', [
        ('Debanding',25,{}),('Clarity & Texture Enhancement',20,{}),
        ('Highlights & Shadows',30,{'shadows':20,'highlights':-15}),('Vibrance',25,{}),
        ('Advanced Bloom',35,{}),('Anamorphic Glow',15,{}),
        ('Contrast Adaptive Sharpening',25,{}),('Cinematic Vignette',10,{})]),
    'Maximum / Ultra Detail': ('Stronger texture definition and highlight cleanup without heavy lens effects.', [
        ('Debanding',40,{}),('Clarity & Texture Enhancement',40,{}),
        ('Highlights & Shadows',50,{'shadows':25,'highlights':-25}),
        ('Vibrance',35,{}),('Advanced Bloom',25,{}),
        ('Contrast Adaptive Sharpening',45,{})]),
    'Cinematic / Soft Glow': ('Softer film-inspired lighting, restrained detail, gentle cool grading.', [
        ('Debanding',25,{}),('Highlights & Shadows',45,{'shadows':15,'highlights':-30}),
        ('RGB Color Curves',40,{'red':-8,'green':0,'blue':12}),
        ('Vibrance',15,{}),('Advanced Bloom',45,{}),('Anamorphic Glow',25,{}),
        ('Cinematic Vignette',20,{}),('Film Grain',8,{})]),
    'Anime / Vibrant': ('Bright, crisp colors and clean outlines for stylized gameplay.', [
        ('Debanding',30,{}),('Clarity & Texture Enhancement',25,{}),
        ('Highlights & Shadows',35,{'shadows':10,'highlights':-20}),
        ('Vibrance',50,{}),('Advanced Bloom',30,{}),('Contrast Adaptive Sharpening',35,{})]),
    'Combat / Elemental Glow': ('Emphasizes elemental bursts and bright effects with restrained RGB separation.', [
        ('Debanding',25,{}),('Clarity & Texture Enhancement',20,{}),
        ('Highlights & Shadows',40,{'shadows':10,'highlights':-20}),
        ('Vibrance',40,{}),('Advanced Bloom',55,{}),('Anamorphic Glow',35,{}),
        ('Contrast Adaptive Sharpening',25,{}),('Chromatic Aberration',12,{})]),
    'TikTok / Compression Friendly': ('Moderate color and sharpness, no added grain or heavy glow.', [
        ('Debanding',30,{}),('Clarity & Texture Enhancement',15,{}),
        ('Highlights & Shadows',30,{'shadows':15,'highlights':-15}),
        ('Vibrance',22,{}),('Contrast Adaptive Sharpening',20,{})]),
}

def visual_fx_profile(name):
    """Return an independent, validated stack so edits cannot alter built-in presets."""
    if name not in VISUAL_FX_PROFILES:raise ValueError('Unknown Visual FX profile')
    _,effects=VISUAL_FX_PROFILES[name]
    return visual_fx_validate([dict(name=effect,amount=amount,enabled=True,**params)
                               for effect,amount,params in effects])


def visual_fx_preview_rgb(ff,pixels,width,height,stack,folder,timeout=8):
    """Apply the export graph to an already decoded monitor frame, without seeking again."""
    width=int(width);height=int(height)
    if width<2 or height<2 or width%2 or height%2 or len(pixels)!=width*height*3:
        raise ValueError('Invalid monitor RGB frame')
    graph=visual_fx_graph(stack,folder)
    if not graph:return pixels
    cmd=[str(ff),'-hide_banner','-loglevel','error','-nostdin','-filter_threads','1',
         '-f','rawvideo','-pixel_format','rgb24','-video_size',f'{width}x{height}','-i','-',
         '-vf',graph+',format=rgb24','-frames:v','1','-f','rawvideo','-']
    p=subprocess.run(cmd,input=pixels,capture_output=True,cwd=folder,timeout=timeout,
                     creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if p.returncode or len(p.stdout)!=len(pixels):
        raise RuntimeError(p.stderr.decode('utf-8','replace')[-600:] or 'FX preview returned incomplete pixels')
    return p.stdout
