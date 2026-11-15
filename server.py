"""Local video-to-voice library and CPU speech synthesis."""
import json, re, shutil, subprocess, threading, uuid, socket, hashlib, wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'
DATA.mkdir(parents=True, exist_ok=True)
LOCK = threading.Lock()
TASKS = {}
TTS = None
STYLES = {
    'natural': {'name':'Tự nhiên', 'speed':1.0, 'pause':0.12},
    'horror': {'name':'Truyện ma', 'speed':0.88, 'pause':0.85},
    'novel': {'name':'Tiểu thuyết', 'speed':0.96, 'pause':0.4},
    'intimate': {'name':'Tâm sự', 'speed':0.91, 'pause':0.6},
    'children': {'name':'Thiếu nhi', 'speed':1.06, 'pause':0.3},
    'news': {'name':'Tin tức', 'speed':1.1, 'pause':0.18},
}

def split_text(text, limit=800):
    parts = []
    while text:
        end = min(len(text), limit)
        if end < len(text):
            sentences = [m.end() for m in re.finditer(r'[.!?…\n]\s+', text[:end])]
            cuts = sentences or [m.end() for m in re.finditer(r'\s+', text[:end])]
            if cuts: end = cuts[-1]
        parts.append(text[:end]); text = text[end:]
    return parts

def join_wavs(paths, output, pause=0):
    with wave.open(str(output), 'wb') as dest:
        fmt = None
        for path in paths:
            with wave.open(str(path), 'rb') as source:
                current = (source.getnchannels(), source.getsampwidth(), source.getframerate())
                if fmt is None:
                    fmt = current; dest.setnchannels(fmt[0]); dest.setsampwidth(fmt[1]); dest.setframerate(fmt[2])
                if current != fmt: raise ValueError('Định dạng các đoạn âm thanh không khớp.')
                if path != paths[0] and pause:
                    dest.writeframesraw(b'\0' * int(fmt[2]*pause) * fmt[0]*fmt[1])
                while True:
                    chunk = source.readframes(65536)
                    if not chunk: break
                    dest.writeframesraw(chunk)

def folder(voice_id):
    if not re.fullmatch('[a-f0-9]{32}', voice_id):
        raise ValueError('Mã giọng không hợp lệ.')
    p = DATA / voice_id
    if not p.is_dir():
        raise ValueError('Không tìm thấy giọng.')
    return p

def generate(task_id, voice_id, text, style='natural'):
    global TTS
    try:
        with LOCK:
            TASKS[task_id] = {'status': 'running', 'progress':0, 'done':0, 'total':len(split_text(text)), 'message': 'Đang nạp mô hình / tạo âm thanh. Lần đầu cần tải model.'}
            from vieneu import Vieneu
            if TTS is None:
                TTS = Vieneu(backend='onnx')
            sample = folder(voice_id) / 'sample.wav'
            preset = STYLES[style]
            key = hashlib.sha256(sample.read_bytes() + text.encode('utf-8') + json.dumps(preset,sort_keys=True).encode() + b'vieneu-3.8.4-chunks-v2').hexdigest()
            cache = DATA / 'speech-cache' / key
            cache.mkdir(parents=True, exist_ok=True)
            (cache / 'text.txt').write_text(text, encoding='utf-8')
            paths = []
            parts = split_text(text)
            for i, part in enumerate(parts):
                TASKS[task_id] = {'status':'running','progress':int(95*i/len(parts)), 'done':i, 'total':len(parts), 'message':f'Đang tạo đoạn {i+1}/{len(parts)}. Đoạn đã xong được lưu để chạy tiếp.'}
                path = cache / f'{i:05d}.wav'
                if not path.exists():
                    audio = TTS.infer(part, ref_audio=str(sample), denoise=False)
                    temp = cache / f'{i:05d}.tmp.wav'
                    TTS.save(audio, str(temp))
                    if preset['speed'] != 1:
                        ffmpeg = shutil.which('ffmpeg')
                        if not ffmpeg: raise ValueError('Cần FFmpeg để điều chỉnh nhịp kể.')
                        adjusted = cache / f'{i:05d}.adjusted.wav'
                        subprocess.run([ffmpeg,'-v','error','-nostdin','-y','-i',str(temp),'-af',f"atempo={preset['speed']}",'-c:a','pcm_s16le',str(adjusted)],check=True,capture_output=True,timeout=120,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                        adjusted.replace(path); temp.unlink(missing_ok=True)
                    else: temp.replace(path)
                paths.append(path)
                TASKS[task_id].update(progress=int(95*(i+1)/len(parts)),done=i+1)
            TASKS[task_id] = {'status':'running','progress':95,'done':len(parts),'total':len(parts),'message':'Đang ghép các đoạn thành file WAV…'}
            join_wavs(paths, DATA / (task_id + '.wav'), preset['pause'])
        TASKS[task_id] = {'status': 'complete', 'progress':100,'done':len(parts),'total':len(parts),'message':'Đã hoàn tất âm thanh.', 'url': '/audio/' + task_id + '.wav'}
    except Exception as e:
        TASKS[task_id] = {**TASKS.get(task_id,{}), 'status': 'failed', 'message': str(e)}

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def reply(self, value, status=200, mime='application/json; charset=utf-8'):
        body = json.dumps(value, ensure_ascii=False).encode() if isinstance(value, (dict, list)) else value
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        path = urlsplit(self.path).path
        try:
            if path == '/api/voices':
                return self.reply([json.loads(p.read_text(encoding='utf-8')) for p in DATA.glob('*/voice.json')])
            if path == '/api/styles': return self.reply(STYLES)
            if path.startswith('/api/tasks/'):
                return self.reply(TASKS.get(path.split('/')[-1], {'status': 'failed', 'message': 'Không tìm thấy tác vụ.'}))
            if path in ['/', '/voice.js', '/voice.css']:
                p = ROOT / 'web' / ('voice.html' if path == '/' else path[1:])
                return self.reply(p.read_bytes(), mime={'.html':'text/html; charset=utf-8','.js':'text/javascript; charset=utf-8','.css':'text/css; charset=utf-8'}[p.suffix])
            if re.fullmatch(r'/audio/[a-f0-9]{32}\.wav', path):
                audio = DATA / path.split('/')[-1]
                self.send_response(200)
                self.send_header('Content-Type', 'audio/wav')
                self.send_header('Content-Length', str(audio.stat().st_size))
                self.end_headers()
                with audio.open('rb') as source: shutil.copyfileobj(source, self.wfile, 256*1024)
                return
            if re.fullmatch(r'/sample/[a-f0-9]{32}', path):
                return self.reply((folder(path.split('/')[-1]) / 'sample.wav').read_bytes(), mime='audio/wav')
            self.reply({'error':'Không tìm thấy.'},404)
        except (ValueError, OSError) as e: self.reply({'error':str(e)},400)
    def do_POST(self):
        n = 0
        received = 0
        try:
            n = int(self.headers.get('Content-Length', 0))
            if self.headers.get('X-Studio') != '1' or self.headers.get('Origin') not in (None, f'http://localhost:{self.server.server_port}', f'http://127.0.0.1:{self.server.server_port}'):
                raise ValueError('Chỉ chấp nhận yêu cầu từ trang cục bộ.')
            path = urlsplit(self.path).path
            if path == '/api/voices':
                if not 0 < n <= 500 * 1024 * 1024: raise ValueError('Chọn file tối đa 500 MB.')
                q = parse_qs(urlsplit(self.path).query)
                name = q.get('name',[''])[0].strip()[:80]
                start = float(q.get('start',['0'])[0]); duration = float(q.get('duration',['6'])[0])
                if not name or not 0 <= start <= 86400 or not 3 <= duration <= 8 or q.get('consent') != ['1']:
                    raise ValueError('Nhập tên, đoạn mẫu 3–8 giây và xác nhận quyền sử dụng.')
                ffmpeg = shutil.which('ffmpeg')
                if not ffmpeg: raise ValueError('Chưa cài FFmpeg.')
                vid = uuid.uuid4().hex; p = DATA / vid; p.mkdir()
                try:
                    with (p/'source').open('wb') as f:
                        left = n
                        while left:
                            chunk = self.rfile.read(min(left, 1024*1024))
                            if not chunk: raise ValueError('Tải file bị gián đoạn.')
                            received += len(chunk)
                            f.write(chunk); left -= len(chunk)
                    result = subprocess.run([ffmpeg,'-v','error','-nostdin','-y','-ss',str(start),'-i',str(p/'source'),'-t',str(duration),'-vn','-ac','1','-ar','24000',str(p/'sample.wav')],capture_output=True, timeout=120, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                    import wave
                    if result.returncode: raise ValueError('Không lấy được âm thanh. Kiểm tra video có giọng nói và mốc bắt đầu.')
                    with wave.open(str(p/'sample.wav')) as w:
                        if w.getnframes()/w.getframerate() < 3: raise ValueError('Đoạn đã chọn ngắn hơn 3 giây. Chọn mốc sớm hơn.')
                    info = {'id':vid,'name':name,'start':start,'duration':duration}
                    (p/'voice.json').write_text(json.dumps(info,ensure_ascii=False),encoding='utf-8')
                except Exception:
                    shutil.rmtree(p); raise
                finally:
                    (p/'source').unlink(missing_ok=True)
                return self.reply(info,201)
            if not 0 < n <= 2000000: raise ValueError('Nội dung quá lớn.')
            payload = self.rfile.read(n); received = len(payload)
            d = json.loads(payload)
            if path == '/api/speech':
                folder(d['voice']); text = d.get('text','').strip()
                style = d.get('style', 'natural')
                if style not in STYLES: raise ValueError('Phong cách kể không hợp lệ.')
                if not 1 <= len(text) <= 200000: raise ValueError('Nhập từ 1 đến 200.000 ký tự.')
                if any(t['status'] in ['queued','running'] for t in TASKS.values()): raise ValueError('Đang tạo giọng, vui lòng chờ tác vụ hiện tại.')
                tid = uuid.uuid4().hex; TASKS[tid] = {'status':'queued','progress':0,'done':0,'total':len(split_text(text))}
                threading.Thread(target=generate,args=(tid,d['voice'],text,style),daemon=True).start()
                return self.reply({'id':tid},202)
            if path == '/api/rename':
                p = folder(d['voice']); name = str(d.get('name','')).strip()[:80]
                if not name: raise ValueError('Tên giọng không được trống.')
                info = json.loads((p/'voice.json').read_text(encoding='utf-8')); info['name'] = name
                (p/'voice.json').write_text(json.dumps(info,ensure_ascii=False),encoding='utf-8')
                return self.reply(info)
            if path == '/api/delete':
                if any(t['status'] in ['queued','running'] for t in TASKS.values()):
                    raise ValueError('Chờ tạo âm thanh xong rồi xóa giọng.')
                with LOCK:
                    p = folder(d['voice'])
                    trash = DATA / 'trash'
                    trash.mkdir(exist_ok=True)
                    p.rename(trash / (p.name + '-' + uuid.uuid4().hex))
                return self.reply({'deleted': True})
            raise ValueError('Không tìm thấy thao tác.')
        except Exception as e:
            # Closing a connection with unread upload bytes can hide the JSON
            # validation error behind Chromium's generic "Failed to fetch".
            if 0 < n <= 500*1024*1024 and received < n:
                self.connection.settimeout(20)
                try:
                    while received < n:
                        chunk = self.rfile.read(min(1024*1024, n-received))
                        if not chunk: break
                        received += len(chunk)
                except OSError: pass
            print(ascii(f'POST {urlsplit(self.path).path}: {type(e).__name__}: {e}'),flush=True)
            self.reply({'error':str(e)},400)

class VoiceServer(ThreadingHTTPServer):
    allow_reuse_address = False
    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=3211)
    args = parser.parse_args()
    print(f'Voice Studio: http://127.0.0.1:{args.port}', flush=True)
    VoiceServer(('127.0.0.1', args.port), Handler).serve_forever()
