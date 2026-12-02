import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'source'))
import engine

class QuietConsoleTests(unittest.TestCase):
    def test_windows_flag(self):
        with patch.object(engine.os,'name','nt'), patch.object(engine.subprocess,'CREATE_NO_WINDOW',0x08000000,create=True):
            self.assertEqual(engine._quiet_process_flags(),0x08000000)
        with patch.object(engine.os,'name','posix'):
            self.assertEqual(engine._quiet_process_flags(),0)

    def test_probe_and_render_flags(self):
        flag=0x08000000
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'video.mp4';path.touch()
            result=SimpleNamespace(returncode=0,stdout=json.dumps({'format':{'duration':'2'},'streams':[{'codec_type':'video','width':320,'height':180,'avg_frame_rate':'30/1'}]}))
            with patch.object(engine,'_quiet_process_flags',return_value=flag), patch.object(engine,'get_ffprobe',return_value='ffprobe'), patch.object(engine.subprocess,'run',return_value=result) as call:
                self.assertEqual(engine.probe(str(path)).duration,2)
                self.assertEqual(call.call_args.kwargs['creationflags'],flag)
            result=SimpleNamespace(stderr='Duration: 00:00:02.00, start: 0.0\nVideo: h264, 320x180, 30 fps')
            with patch.object(engine,'_quiet_process_flags',return_value=flag), patch.object(engine,'get_ffprobe',return_value=None), patch.object(engine,'get_ffmpeg',return_value='ffmpeg'), patch.object(engine.subprocess,'run',return_value=result) as call:
                self.assertEqual(engine.probe(str(path)).duration,2)
                self.assertEqual(call.call_args.kwargs['creationflags'],flag)
            process=SimpleNamespace(poll=lambda:0,returncode=0)
            with patch.object(engine,'_quiet_process_flags',return_value=flag),patch.object(engine.subprocess,'Popen',return_value=process) as call:
                engine._execute(['ffmpeg','-version'],None)
                self.assertEqual(call.call_args.kwargs['creationflags'],flag)

if __name__=='__main__':unittest.main()
