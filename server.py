"""Local video-to-voice library and CPU speech synthesis."""
import json, re, shutil, subprocess, threading, uuid, socket, hashlib, wave, array, sys
import html, os, time, secrets, urllib.request, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'
DATA.mkdir(parents=True, exist_ok=True)
VIDEO_DATA = DATA / 'videos'
VIDEO_DATA.mkdir(exist_ok=True)
LOCK = threading.Lock()
TASKS = {}
TTS = None
WHISPER = None
OAUTH_STATES = {}
SOCIAL_FILE = DATA / 'social-accounts.json'
STYLES = {
    'natural': {'name':'Tự nhiên', 'speed':1.0, 'pause':0.12},
    'horror': {'name':'Truyện ma', 'speed':0.88, 'pause':0.0},
    'novel': {'name':'Tiểu thuyết', 'speed':0.96, 'pause':0.4},
    'intimate': {'name':'Tâm sự', 'speed':0.91, 'pause':0.6},
    'audiobook': {'name':'S\u00e1ch n\u00f3i', 'speed':0.93, 'pause':0.32, 'chunk_chars':520, 'sentences_per_chunk':2},
    'dramatic': {'name':'K\u1ecbch t\u00ednh', 'speed':0.88, 'pause':0.55, 'chunk_chars':420, 'sentences_per_chunk':1},
    'warm': {'name':'K\u1ec3 \u1ea5m \u00e1p', 'speed':0.96, 'pause':0.42, 'chunk_chars':600, 'sentences_per_chunk':3},
    'children': {'name':'Thiếu nhi', 'speed':1.06, 'pause':0.3},
    'news': {'name':'Tin tức', 'speed':1.1, 'pause':0.18},
}

def config():
    result={}
    env=ROOT/'.env'
    if env.exists():
        for line in env.read_text(encoding='utf-8-sig').splitlines():
            line=line.strip()
            if line and not line.startswith('#') and '=' in line:
                k,v=line.split('=',1); result[k.strip()]=v.strip().strip('"\'')
    try: result.update(json.loads((DATA/'social-config.json').read_text(encoding='utf-8')))
    except (OSError,ValueError): pass
    result.update(os.environ)
    return result

def social_accounts():
    try: return json.loads(SOCIAL_FILE.read_text(encoding='utf-8'))
    except (OSError,ValueError): return {}

def save_social_accounts(accounts):
    SOCIAL_FILE.write_text(json.dumps(accounts,ensure_ascii=False,indent=2),encoding='utf-8')

def saved_stories():
    path = DATA / 'stories.json'
    try: stories = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError): stories = []
    return stories if isinstance(stories, list) else []

def write_saved_stories(stories):
    (DATA / 'stories.json').write_text(json.dumps(stories,ensure_ascii=False,indent=2),encoding='utf-8')

def saved_audio():
    files = []
    for path in DATA.glob('[0-9a-f]' * 32 + '.wav'):
        try:
            try: name=json.loads((DATA/(path.stem+'.json')).read_text(encoding='utf-8')).get('name') or path.stem
            except (OSError,ValueError): name=path.stem
            files.append({'id':path.stem,'name':name,'size':path.stat().st_size,'updated_at':path.stat().st_mtime,'url':'/audio/'+path.name})
        except OSError: pass
    return sorted(files,key=lambda item:item['updated_at'],reverse=True)

def http_json(url, method='GET', data=None, headers=None, timeout=60):
    headers=dict(headers or {})
    if data is None: payload=None
    elif isinstance(data,dict) and headers.get('Content-Type','').startswith('application/json'):
        payload=json.dumps(data).encode()
    elif isinstance(data,dict):
        payload=urllib.parse.urlencode(data).encode();headers.setdefault('Content-Type','application/x-www-form-urlencoded')
    else: payload=json.dumps(data).encode()
    request=urllib.request.Request(url,data=payload,headers=headers,method=method)
    try:
        with urllib.request.urlopen(request,timeout=timeout) as response: return json.loads(response.read().decode())
    except urllib.error.HTTPError as error:
        detail=error.read().decode(errors='replace')
        try: detail=json.dumps(json.loads(detail).get('error',detail),ensure_ascii=False)
        except (ValueError,AttributeError): pass
        raise ValueError(f'Social API lỗi {error.code}: {detail[:700]}') from error

def publish_facebook(video_id,page_id,caption):
    accounts=social_accounts();page=next((p for p in accounts.get('facebook',{}).get('pages',[]) if p.get('id')==page_id),None)
    if not page: raise ValueError('Trang Facebook chưa được liên kết hoặc không có quyền đăng bài.')
    if not re.fullmatch('[a-f0-9]{32}',video_id): raise ValueError('Video ID không hợp lệ.')
    path=prepare_social_video(video_id)
    cfg=config();version=cfg.get('META_GRAPH_VERSION','v27.0');base=f'https://graph.facebook.com/{version}/{page_id}/video_reels'
    started=http_json(base,method='POST',data={'upload_phase':'start','access_token':page['access_token']})
    data=path.read_bytes();upload_url=started.get('upload_url') or f'https://rupload.facebook.com/video-upload/{version}/{started["video_id"]}'
    request=urllib.request.Request(upload_url,data=data,headers={'Authorization':'OAuth '+page['access_token'],'offset':'0','file_size':str(len(data)),'Content-Type':'application/octet-stream'},method='POST')
    try:
        with urllib.request.urlopen(request,timeout=600) as response: response.read()
    except urllib.error.HTTPError as error: raise ValueError('Facebook upload lỗi: '+error.read().decode(errors='replace')[:500]) from error
    finished=http_json(base,method='POST',data={'upload_phase':'finish','video_id':started['video_id'],'video_state':'PUBLISHED','description':caption,'access_token':page['access_token']})
    return {'platform':'facebook','video_id':started['video_id'],'post_id':finished.get('post_id'),'message':'Đã gửi Reel lên Trang Facebook.'}

def publish_tiktok(video_id,caption,privacy):
    accounts=social_accounts();account=accounts.get('tiktok')
    if not account: raise ValueError('Chưa liên kết TikTok.')
    if not re.fullmatch('[a-f0-9]{32}',video_id): raise ValueError('Video ID không hợp lệ.')
    path=prepare_social_video(video_id)
    cfg=config()
    if account.get('expires_at',0)<time.time()+600:
        if not account.get('refresh_token'): raise ValueError('TikTok access token hết hạn. Hãy liên kết lại tài khoản.')
        token=http_json('https://open.tiktokapis.com/v2/oauth/token/',method='POST',data={'client_key':cfg['TIKTOK_CLIENT_KEY'],'client_secret':cfg['TIKTOK_CLIENT_SECRET'],'grant_type':'refresh_token','refresh_token':account['refresh_token']}).get('data',{})
        account.update({'access_token':token['access_token'],'refresh_token':token.get('refresh_token',account['refresh_token']),'expires_at':time.time()+int(token.get('expires_in',86400)),'refresh_expires_at':time.time()+int(token.get('refresh_expires_in',31536000))})
        accounts['tiktok']=account;save_social_accounts(accounts)
    creator=http_json('https://open.tiktokapis.com/v2/post/publish/creator_info/query/',method='POST',data={},headers={'Authorization':'Bearer '+account['access_token'],'Content-Type':'application/json; charset=UTF-8'})
    info=creator.get('data',{});options=info.get('privacy_level_options',[])
    if privacy not in options: raise ValueError('Chọn chế độ riêng tư trong các lựa chọn hiện tại của tài khoản TikTok.')
    size=path.stat().st_size;chunk_size=size if size<5*1024*1024 else 64*1024*1024;total=(size+chunk_size-1)//chunk_size
    initialized=http_json('https://open.tiktokapis.com/v2/post/publish/video/init/',method='POST',data={'post_info':{'title':caption[:2200],'privacy_level':privacy,'disable_duet':False,'disable_comment':False,'disable_stitch':False,'is_aigc':True},'source_info':{'source':'FILE_UPLOAD','video_size':size,'chunk_size':chunk_size,'total_chunk_count':total}},headers={'Authorization':'Bearer '+account['access_token'],'Content-Type':'application/json; charset=UTF-8'})
    initialized=initialized.get('data',{})
    if not initialized.get('upload_url'): raise ValueError('TikTok không cấp URL upload.')
    with path.open('rb') as source:
        offset=0
        while offset<size:
            chunk=source.read(chunk_size);last=offset+len(chunk)-1
            request=urllib.request.Request(initialized['upload_url'],data=chunk,headers={'Content-Type':'video/mp4','Content-Length':str(len(chunk)),'Content-Range':f'bytes {offset}-{last}/{size}'},method='PUT')
            try:
                with urllib.request.urlopen(request,timeout=600) as response: response.read()
            except urllib.error.HTTPError as error: raise ValueError('TikTok upload lỗi: '+error.read().decode(errors='replace')[:500]) from error
            offset=last+1
    return {'platform':'tiktok','publish_id':initialized.get('publish_id'),'message':'Video đã gửi TikTok để xử lý và đăng.'}

def prepare_social_video(video_id):
    source=VIDEO_DATA/(video_id+'.mp4');target=VIDEO_DATA/(video_id+'-social.mp4')
    if not source.is_file(): raise ValueError('Không tìm thấy video MP4.')
    if target.is_file() and target.stat().st_mtime>=source.stat().st_mtime: return target
    ffmpeg=shutil.which('ffmpeg')
    if not ffmpeg: raise ValueError('Cần FFmpeg để chuẩn bị video đăng mạng xã hội.')
    result=subprocess.run([ffmpeg,'-v','error','-nostdin','-y','-i',str(source),'-vf','fps=30,format=yuv420p','-r','30','-c:v','libx264','-preset','veryfast','-crf','22','-c:a','aac','-ar','48000','-ac','2','-movflags','+faststart',str(target)],capture_output=True,text=True,timeout=1800,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode: target.unlink(missing_ok=True);raise ValueError('Không thể chuẩn bị video để đăng: '+result.stderr[-500:])
    return target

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

def split_text_for_style(text, style):
    limit = STYLES[style].get('chunk_chars', 800)
    if limit >= 800:
        return split_text(text, limit)
    parts = []
    max_sentences = STYLES[style].get('sentences_per_chunk', 99)
    for paragraph in re.split(r'\n+', text):
        sentences = re.split(r'(?<=[.!?\u2026])\s+', paragraph.strip())
        current = ''
        sentence_count = 0
        for sentence in filter(None, sentences):
            if len(sentence) > limit:
                if current: parts.append(current); current = ''; sentence_count = 0
                parts.extend(split_text(sentence, limit))
            elif current and (len(current) + 1 + len(sentence) > limit or sentence_count >= max_sentences):
                parts.append(current); current = sentence; sentence_count = 1
            else:
                current = (current + ' ' + sentence).strip(); sentence_count += 1
        if current: parts.append(current)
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

def trim_wav_edges(path, threshold=180, keep_ms=35):
    with wave.open(str(path),'rb') as source:
        channels=source.getnchannels(); width=source.getsampwidth(); rate=source.getframerate()
        if width!=2: return
        params=source.getparams(); raw=source.readframes(source.getnframes())
    samples=array.array('h'); samples.frombytes(raw)
    if sys.byteorder!='little': samples.byteswap()
    frame_count=len(samples)//channels
    first=next((i for i in range(frame_count) if max(abs(samples[i*channels+c]) for c in range(channels))>=threshold),None)
    if first is None: return
    last=next((i for i in range(frame_count-1,-1,-1) if max(abs(samples[i*channels+c]) for c in range(channels))>=threshold),first)
    pad=rate*keep_ms//1000; begin=max(0,first-pad); finish=min(frame_count,last+pad+1)
    if begin==0 and finish==frame_count: return
    trimmed=array.array('h',samples[begin*channels:finish*channels])
    if sys.byteorder!='little': trimmed.byteswap()
    temp=Path(path).with_suffix('.trim.wav')
    with wave.open(str(temp),'wb') as dest:
        dest.setparams(params);dest.writeframes(trimmed.tobytes())
    temp.replace(path)

def folder(voice_id):
    if not re.fullmatch('[a-f0-9]{32}', voice_id):
        raise ValueError('Mã giọng không hợp lệ.')
    p = DATA / voice_id
    if not p.is_dir():
        raise ValueError('Không tìm thấy giọng.')
    return p

def transcribe_audio(audio_path):
    global WHISPER
    from faster_whisper import WhisperModel
    if WHISPER is None:
        WHISPER = WhisperModel('small', device='cpu', compute_type='int8')
    for language, use_vad in [('vi',True),('vi',False),(None,False)]:
        segments, _ = WHISPER.transcribe(str(audio_path), language=language, vad_filter=use_vad, word_timestamps=True, condition_on_previous_text=False)
        words=[]
        for segment in segments:
            if segment.words:
                words.extend({'start':w.start,'end':w.end,'text':w.word} for w in segment.words if w.word.strip())
            elif segment.text.strip():
                words.append({'start':segment.start,'end':segment.end,'text':segment.text.strip()})
        scenes=[]; current=[]; begin=0
        for word in words:
            if not current: begin=word['start']
            current.append(word)
            text=re.sub(r'\s+([,.!?…;:])',r'\1',''.join(w['text'] for w in current).strip())
            elapsed=word['end']-begin
            if elapsed>=5 and (re.search(r'[.!?…]["”’)]?$',text) or elapsed>=9):
                scenes.append({'start':begin,'end':word['end'],'text':text});current=[]
        if current:
            text=re.sub(r'\s+([,.!?…;:])',r'\1',''.join(w['text'] for w in current).strip())
            scenes.append({'start':begin,'end':current[-1]['end'],'text':text})
        if scenes: return scenes
    return []

def scene_art(scene, index):
    text=scene.lower()
    themes={
        'forest':(['rừng','cây','lá','woods','forest'],('#071d1b','#183b32','#d2ac73')),
        'bedroom':(['phòng ngủ','giường','phòng','bedroom','room'],('#171b2d','#303047','#d6a96e')),
        'child':(['con gái','đứa trẻ','em bé','trẻ con','cười','child','girl','baby'],('#211c35','#59425e','#f5c982')),
        'house':(['nhà','cửa','hành lang','cầu thang','house','door','hall'],('#201b1c','#57403a','#e8b978')),
        'water':(['sông','biển','nước','mưa','lake','sea','rain'],('#071c2b','#19506a','#a8d5dc')),
        'road':(['đường','xe','đi bộ','phố','road','street','car'],('#171b25','#37404b','#d6bd84')),
        'mountain':(['núi','đồi','hang','mountain','cave'],('#171c2c','#414256','#d7b679')),
    }
    order=('child','forest','bedroom','house','water','road','mountain')
    key=next((name for name in order if any(t in text for t in themes[name][0])),'dream')
    if key=='dream' and not text.strip(): key=['dream','forest','road','water','mountain'][index%5]
    palette=themes.get(key,([],('#111827','#344257','#c5b4e3')))[1]
    a,b,light=palette
    shapes={
      'forest':'<path d="M0 740L170 180 340 740M220 740L500 80 780 740M600 740L870 220 1100 740M900 740L1190 110 1480 740M1260 740L1510 190 1760 740" fill="#081411"/><path d="M0 680Q900 520 1800 690V1080H0" fill="#101c18"/><circle cx="1390" cy="250" r="105" fill="{light}" opacity=".5"/>',
      'bedroom':'<rect x="170" y="230" width="600" height="410" rx="12" fill="#293047"/><rect x="220" y="280" width="500" height="310" fill="#778094"/><path d="M0 700H1800V1080H0Z" fill="#11121c"/><path d="M0 700H960V1080H0Z" fill="#282536"/><rect x="980" y="390" width="470" height="430" fill="#10121f"/><path d="M980 390V820M1450 390V820" stroke="#785f43" stroke-width="18"/>',
      'child':'<circle cx="900" cy="520" r="190" fill="#090b16"/><path d="M710 480Q730 240 900 300Q1070 240 1090 480L1050 620H750Z" fill="#080912"/><circle cx="840" cy="500" r="20" fill="{light}"/><circle cx="960" cy="500" r="20" fill="{light}"/><path d="M850 610Q900 680 950 610" fill="none" stroke="{light}" stroke-width="12"/><path d="M0 820Q900 650 1800 820V1080H0" fill="#151426"/>',
      'house':'<path d="M280 470L900 120 1520 470V1080H280Z" fill="#211d22"/><rect x="450" y="560" width="300" height="520" fill="#10121b"/><rect x="1050" y="560" width="300" height="520" fill="#090b14"/><path d="M900 450V1080" stroke="{light}" stroke-width="8" opacity=".6"/><circle cx="1270" cy="810" r="18" fill="{light}"/>',
      'water':'<path d="M0 570Q250 500 500 570T1000 570T1500 570T2000 570V1080H0Z" fill="#12394c"/><path d="M0 700Q250 620 500 700T1000 700T1500 700T2000 700" fill="none" stroke="{light}" stroke-width="9" opacity=".55"/><circle cx="1320" cy="300" r="115" fill="{light}" opacity=".75"/>',
      'road':'<path d="M710 1080L810 510H990L1090 1080Z" fill="#17191e"/><path d="M890 1080L895 850H905L910 1080M875 760L885 650H915L925 760" fill="{light}" opacity=".8"/><circle cx="420" cy="360" r="160" fill="{light}" opacity=".5"/>',
      'mountain':'<path d="M0 830L460 270 750 700 1100 150 1800 900V1080H0Z" fill="#222738"/><path d="M1100 150L1000 440 1110 390 1190 480Z" fill="{light}" opacity=".8"/><circle cx="1450" cy="270" r="95" fill="{light}" opacity=".6"/>',
      'dream':'<circle cx="1350" cy="260" r="135" fill="{light}" opacity=".8"/><path d="M0 770Q320 570 650 760T1300 720T1900 780V1080H0Z" fill="#20263a"/><path d="M0 900Q400 730 800 900T1600 870T2100 930V1080H0Z" fill="#111825"/><circle cx="300" cy="230" r="5" fill="white"/><circle cx="620" cy="160" r="4" fill="white"/><circle cx="1040" cy="290" r="5" fill="white"/>'
    }
    if key=='child':
        figure='<ellipse cx="900" cy="935" rx="190" ry="38" fill="#060710" opacity=".7"/><path d="M765 930Q760 730 810 640L790 500Q790 360 900 350Q1010 360 1010 500L990 640Q1040 730 1035 930Z" fill="#090b15"/><circle cx="900" cy="480" r="118" fill="#11121c"/><path d="M778 475Q755 328 900 325Q1045 328 1022 475Q986 405 900 412Q814 405 778 475Z" fill="#05060d"/><circle cx="855" cy="485" r="12" fill="{light}"/><circle cx="945" cy="485" r="12" fill="{light}"/>'
    else:
        figure='<ellipse cx="900" cy="950" rx="210" ry="42" fill="#060710" opacity=".7"/><path d="M820 920Q825 760 790 620L815 540Q840 505 900 505Q960 505 985 540L1010 620Q975 760 980 920Z" fill="#11121b" stroke="#716479" stroke-width="5"/><circle cx="900" cy="445" r="82" fill="#c09b81"/><path d="M818 455Q790 350 900 340Q1010 350 982 455L957 415Q900 390 843 415Z" fill="#111019"/><path d="M850 920L830 1065M950 920L970 1065" stroke="#090b13" stroke-width="46" stroke-linecap="round"/>'
    svg=f'<svg xmlns="http://www.w3.org/2000/svg" width="1800" height="1080" viewBox="0 0 1800 1080"><defs><linearGradient id="g" x2="0" y2="1"><stop stop-color="{a}"/><stop offset="1" stop-color="{b}"/></linearGradient><radialGradient id="v"><stop stop-color="transparent"/><stop offset="1" stop-color="#05070c" stop-opacity=".72"/></radialGradient><filter id="glow"><feGaussianBlur stdDeviation="32"/></filter></defs><rect width="1800" height="1080" fill="url(#g)"/>{shapes[key].format(light=light)}<circle cx="900" cy="570" r="270" fill="{light}" opacity=".08" filter="url(#glow)"/>{figure.format(light=light)}<rect width="1800" height="1080" fill="url(#v)"/></svg>'
    return svg

def compact_scenes(scenes, limit=100):
    if not isinstance(scenes,list): return []
    scenes=[s for s in scenes if isinstance(s,dict)]
    if len(scenes)<=limit: return scenes
    group_size=(len(scenes)+limit-1)//limit
    merged=[]
    for offset in range(0,len(scenes),group_size):
        group=scenes[offset:offset+group_size]
        merged.append({'start':group[0].get('start',0),'end':group[-1].get('end',0),'text':' '.join(str(s.get('text','')).strip() for s in group if s.get('text'))})
    return merged

def caption_cues(text, start, end, max_chars=34):
    words=str(text).split()
    if not words: return []
    lines=[]; current=''
    for word in words:
        candidate=(current+' '+word).strip()
        if current and len(candidate)>max_chars:
            lines.append(current); current=word
        else: current=candidate
        if current.endswith(('.', '?', '!', '…', ';', ':')):
            lines.append(current); current=''
    if current: lines.append(current)
    total=max(1,sum(len(line) for line in lines)); cursor=float(start); cues=[]
    for i,line in enumerate(lines):
        cue_end=float(end) if i==len(lines)-1 else cursor+(float(end)-float(start))*len(line)/total
        cues.append({'start':cursor,'end':max(cursor+.15,cue_end),'text':line});cursor=cue_end
    return cues

def generate(task_id, voice_id, text, style='natural', audio_name=''):
    global TTS
    try:
        with LOCK:
            parts = split_text_for_style(text, style)
            TASKS[task_id] = {'status': 'running', 'progress':0, 'done':0, 'total':len(parts), 'message': 'Đang nạp mô hình / tạo âm thanh. Lần đầu cần tải model.'}
            from vieneu import Vieneu
            if TTS is None:
                TTS = Vieneu(backend='onnx')
            sample = folder(voice_id) / 'sample.wav'
            preset = STYLES[style]
            key = hashlib.sha256(sample.read_bytes() + text.encode('utf-8') + json.dumps(preset,sort_keys=True).encode() + b'vieneu-3.8.4-chunks-v3-boundary-trim').hexdigest()
            cache = DATA / 'speech-cache' / key
            cache.mkdir(parents=True, exist_ok=True)
            (cache / 'text.txt').write_text(text, encoding='utf-8')
            paths = []
            for i, part in enumerate(parts):
                TASKS[task_id] = {'status':'running','progress':int(95*i/len(parts)), 'done':i, 'total':len(parts), 'message':f'Đang tạo đoạn {i+1}/{len(parts)}. Đoạn đã xong được lưu để chạy tiếp.'}
                path = cache / f'{i:05d}.wav'
                if not path.exists():
                    audio = TTS.infer(part, ref_audio=str(sample), denoise=False)
                    temp = cache / f'{i:05d}.tmp.wav'
                    TTS.save(audio, str(temp))
                    ffmpeg = shutil.which('ffmpeg')
                    if not ffmpeg: raise ValueError('FFmpeg is required to convert generated audio to 16-bit PCM WAV.')
                    normalized = cache / f'{i:05d}.normalized.wav'
                    command = [ffmpeg,'-v','error','-nostdin','-y','-i',str(temp)]
                    if preset['speed'] != 1:
                        command.extend(['-af',f"atempo={preset['speed']}"])
                    command.extend(['-c:a','pcm_s16le',str(normalized)])
                    subprocess.run(command,check=True,capture_output=True,timeout=120,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                    normalized.replace(path); temp.unlink(missing_ok=True)
                trim_wav_edges(path)
                paths.append(path)
                TASKS[task_id].update(progress=int(95*(i+1)/len(parts)),done=i+1)
            TASKS[task_id] = {'status':'running','progress':95,'done':len(parts),'total':len(parts),'message':'Đang ghép các đoạn thành file WAV…'}
            join_wavs(paths, DATA / (task_id + '.wav'), preset['pause'])
            (DATA/(task_id+'.json')).write_text(json.dumps({'name':audio_name or 'Voice '+task_id[:8]},ensure_ascii=False),encoding='utf-8')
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
            cfg=config()
            if path == '/api/settings':
                custom={}
                try: custom=json.loads((DATA/'social-config.json').read_text(encoding='utf-8'))
                except (OSError,ValueError): pass
                return self.reply({'meta_app_id':cfg.get('META_APP_ID',''),'meta_secret_configured':bool(cfg.get('META_APP_SECRET')),'meta_graph_version':cfg.get('META_GRAPH_VERSION','v27.0'),'tiktok_client_key':cfg.get('TIKTOK_CLIENT_KEY',''),'tiktok_secret_configured':bool(cfg.get('TIKTOK_CLIENT_SECRET')),'subtitle':custom.get('SUBTITLE_SETTINGS',{'font':'Arial','size':30,'color':'#ffffff','y':8,'ratio':'16:9','sample':''}),'facebook_callback':f'http://localhost:{self.server.server_port}/oauth/facebook/callback','tiktok_callback':f'http://127.0.0.1:{self.server.server_port}/oauth/tiktok/callback'})
            if path == '/api/social/status':
                accounts=social_accounts()
                return self.reply({'facebook_configured':bool(cfg.get('META_APP_ID') and cfg.get('META_APP_SECRET')),'tiktok_configured':bool(cfg.get('TIKTOK_CLIENT_KEY') and cfg.get('TIKTOK_CLIENT_SECRET')),'facebook_pages':[{'id':p.get('id'),'name':p.get('name')} for p in accounts.get('facebook',{}).get('pages',[])], 'tiktok':({k:accounts['tiktok'].get(k) for k in ('display_name','open_id','privacy_level_options')} if accounts.get('tiktok') else None)})
            if path in ('/oauth/facebook','/oauth/tiktok'):
                provider=path.rsplit('/',1)[-1]
                state=secrets.token_urlsafe(32); entry={'provider':provider,'created':time.time()}
                if provider=='facebook':
                    if not cfg.get('META_APP_ID') or not cfg.get('META_APP_SECRET'): raise ValueError('Thiếu META_APP_ID hoặc META_APP_SECRET trong file .env.')
                    redirect_uri=f'http://localhost:{self.server.server_port}/oauth/facebook/callback'
                    params={'client_id':cfg['META_APP_ID'],'redirect_uri':redirect_uri,'response_type':'code','scope':'pages_show_list,pages_read_engagement,pages_manage_posts','state':state}
                    target='https://www.facebook.com/'+cfg.get('META_GRAPH_VERSION','v27.0')+'/dialog/oauth?'+urllib.parse.urlencode(params)
                else:
                    if not cfg.get('TIKTOK_CLIENT_KEY') or not cfg.get('TIKTOK_CLIENT_SECRET'): raise ValueError('Thiếu TIKTOK_CLIENT_KEY hoặc TIKTOK_CLIENT_SECRET trong file .env.')
                    redirect_uri=f'http://127.0.0.1:{self.server.server_port}/oauth/tiktok/callback'
                    verifier=''.join(secrets.choice('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~') for _ in range(64))
                    challenge=hashlib.sha256(verifier.encode()).hexdigest();entry['verifier']=verifier
                    params={'client_key':cfg['TIKTOK_CLIENT_KEY'],'response_type':'code','scope':'user.info.basic,video.publish','redirect_uri':redirect_uri,'state':state,'code_challenge':challenge,'code_challenge_method':'S256'}
                    target='https://www.tiktok.com/v2/auth/authorize/?'+urllib.parse.urlencode(params)
                OAUTH_STATES[state]=entry
                self.send_response(302);self.send_header('Location',target);self.end_headers();return
            if path in ('/oauth/facebook/callback','/oauth/tiktok/callback'):
                query=parse_qs(urlsplit(self.path).query);state=query.get('state',[''])[0];entry=OAUTH_STATES.pop(state,None)
                if not entry or entry['provider']!=path.split('/')[2] or time.time()-entry['created']>600: raise ValueError('OAuth state không hợp lệ hoặc đã hết hạn. Hãy kết nối lại.')
                if query.get('error'): raise ValueError(query.get('error_description',['Người dùng đã hủy cấp quyền.'])[0])
                code=query.get('code',[''])[0]
                if not code: raise ValueError('Nền tảng không trả authorization code.')
                accounts=social_accounts()
                if entry['provider']=='facebook':
                    redirect_uri=f'http://localhost:{self.server.server_port}/oauth/facebook/callback';base='https://graph.facebook.com/'+cfg.get('META_GRAPH_VERSION','v27.0')+'/oauth/access_token?'
                    token=http_json(base+urllib.parse.urlencode({'client_id':cfg['META_APP_ID'],'client_secret':cfg['META_APP_SECRET'],'redirect_uri':redirect_uri,'code':code}))
                    long_token=http_json(base+urllib.parse.urlencode({'grant_type':'fb_exchange_token','client_id':cfg['META_APP_ID'],'client_secret':cfg['META_APP_SECRET'],'fb_exchange_token':token['access_token']})).get('access_token',token['access_token'])
                    response=http_json('https://graph.facebook.com/'+cfg.get('META_GRAPH_VERSION','v27.0')+'/me/accounts?fields=id,name,access_token,tasks&access_token='+urllib.parse.quote(long_token))
                    accounts['facebook']={'pages':response.get('data',[]),'connected_at':time.time()}
                    message=f"Đã liên kết Facebook. Tìm thấy {len(response.get('data',[]))} Trang có quyền đăng bài."
                else:
                    redirect_uri=f'http://127.0.0.1:{self.server.server_port}/oauth/tiktok/callback'
                    token=http_json('https://open.tiktokapis.com/v2/oauth/token/',method='POST',data={'client_key':cfg['TIKTOK_CLIENT_KEY'],'client_secret':cfg['TIKTOK_CLIENT_SECRET'],'code':code,'grant_type':'authorization_code','redirect_uri':redirect_uri,'code_verifier':entry['verifier']})
                    token=token.get('data',token);account={'access_token':token['access_token'],'refresh_token':token.get('refresh_token'),'open_id':token.get('open_id'),'expires_at':time.time()+int(token.get('expires_in',86400)),'refresh_expires_at':time.time()+int(token.get('refresh_expires_in',31536000))}
                    creator=http_json('https://open.tiktokapis.com/v2/post/publish/creator_info/query/',method='POST',data={},headers={'Authorization':'Bearer '+account['access_token'],'Content-Type':'application/json; charset=UTF-8'})
                    info=creator.get('data',{});account['display_name']=info.get('creator_nickname') or info.get('creator_username') or 'TikTok';account['privacy_level_options']=info.get('privacy_level_options',[])
                    accounts['tiktok']=account;message='Đã liên kết TikTok.'
                save_social_accounts(accounts)
                content=f'<!doctype html><meta charset="utf-8"><title>Voice Studio · Tài khoản</title><body style="font:16px Segoe UI;background:#101313;color:#e9eee8;padding:40px"><h2>{html.escape(message)}</h2><a style="color:#b9e9a0" href="http://127.0.0.1:{self.server.server_port}/video">Quay lại Voice Studio</a></body>'
                return self.reply(content.encode(),mime='text/html; charset=utf-8')
            if path == '/api/voices':
                return self.reply([json.loads(p.read_text(encoding='utf-8')) for p in DATA.glob('*/voice.json')])
            if path == '/api/styles': return self.reply(STYLES)
            if path == '/api/stories': return self.reply(saved_stories())
            if path == '/api/audio': return self.reply(saved_audio())
            if path == '/api/hyperframes':
                node=subprocess.run(['node','--version'],capture_output=True,text=True,timeout=5,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                version=re.search(r'(\d+)',node.stdout)
                if node.returncode or not version or int(version.group(1))<22:
                    return self.reply({'available':False,'version':f"Node.js 22+ required (found {node.stdout.strip() or 'missing'})"})
                result = subprocess.run(['npx.cmd' if os.name == 'nt' else 'npx', '--yes', 'hyperframes', '--version'], capture_output=True, text=True, timeout=60, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                return self.reply({'available':result.returncode == 0, 'version':(result.stdout or result.stderr).strip()[:120]})
            if re.fullmatch(r'/video-output/[a-f0-9]{32}\.mp4', path):
                output = VIDEO_DATA / path.split('/')[-1]
                if not output.is_file(): return self.reply({'error':'Chưa tìm thấy video.'},404)
                self.send_response(200); self.send_header('Content-Type','video/mp4'); self.send_header('Content-Length',str(output.stat().st_size)); self.send_header('Cache-Control','no-store'); self.end_headers()
                with output.open('rb') as f: shutil.copyfileobj(f,self.wfile,256*1024)
                return
            if re.fullmatch(r'/compressed/[a-f0-9]{32}\.mp3', path):
                output = DATA / 'compressed' / path.split('/')[-1]
                if not output.is_file(): return self.reply({'error':'Không tìm thấy file nén.'},404)
                self.send_response(200); self.send_header('Content-Type','audio/mpeg'); self.send_header('Content-Length',str(output.stat().st_size)); self.send_header('Content-Disposition',f'inline; filename="{output.name}"'); self.end_headers()
                with output.open('rb') as f: shutil.copyfileobj(f,self.wfile,256*1024)
                return
            if path.startswith('/api/tasks/'):
                return self.reply(TASKS.get(path.split('/')[-1], {'status': 'failed', 'message': 'Không tìm thấy tác vụ.'}))
            if path in ['/', '/voice.js', '/voice.css', '/video', '/video.js', '/video.css', '/social-setup', '/settings', '/settings.js', '/story', '/story.js', '/compress', '/compress.js']:
                aliases = {'/video':'video.html','/social-setup':'social-setup.html','/settings':'settings.html','/story':'story.html','/compress':'compress.html'}
                filename = aliases.get(path, 'voice.html' if path == '/' else path[1:])
                p = ROOT / 'web' / filename
                mime = {'.html':'text/html; charset=utf-8','.js':'text/javascript; charset=utf-8','.css':'text/css; charset=utf-8'}[p.suffix]
                return self.reply(p.read_bytes(), mime=mime)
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
            if urlsplit(self.path).path == '/api/settings' and self.headers.get('Origin','') not in (f'http://127.0.0.1:{self.server.server_port}',f'http://localhost:{self.server.server_port}'):
                raise ValueError('Yêu cầu phải đến từ Voice Studio trên máy này.')
            if self.headers.get('X-Studio') != '1' or self.headers.get('Origin') not in (None, f'http://localhost:{self.server.server_port}', f'http://127.0.0.1:{self.server.server_port}'):
                raise ValueError('Chỉ chấp nhận yêu cầu từ trang cục bộ.')
            path = urlsplit(self.path).path
            if path == '/api/compress':
                if not 1 <= n <= 500*1024*1024: raise ValueError('Chọn file audio tối đa 500 MB.')
                if not self.headers.get('Content-Type','').startswith(('audio/','application/octet-stream')): raise ValueError('Hãy gửi file âm thanh.')
                query=parse_qs(urlsplit(self.path).query); bitrate=query.get('bitrate',['96'])[0]
                if bitrate not in ('64','96','128','192'): raise ValueError('Chọn bitrate từ 64 đến 192 kbps.')
                ffmpeg=shutil.which('ffmpeg')
                if not ffmpeg: raise ValueError('Chưa cài FFmpeg.')
                temp=DATA/(uuid.uuid4().hex+'.compress-input'); received=0
                target_dir=DATA/'compressed'; target_dir.mkdir(exist_ok=True); output=target_dir/(uuid.uuid4().hex+'.mp3')
                try:
                    with temp.open('wb') as f:
                        left=n
                        while left:
                            chunk=self.rfile.read(min(left,1024*1024))
                            if not chunk: raise ValueError('Tải file bị gián đoạn.')
                            f.write(chunk); received+=len(chunk); left-=len(chunk)
                    result=subprocess.run([ffmpeg,'-v','error','-nostdin','-y','-i',str(temp),'-vn','-codec:a','libmp3lame','-b:a',bitrate+'k',str(output)],capture_output=True,text=True,timeout=1800,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                    if result.returncode: raise ValueError('Không nén được file audio: '+(result.stderr or 'Định dạng không được hỗ trợ.')[-500:])
                    return self.reply({'url':'/compressed/'+output.name,'original_size':n,'compressed_size':output.stat().st_size},201)
                except Exception:
                    output.unlink(missing_ok=True); raise
                finally: temp.unlink(missing_ok=True)
            if path == '/api/analyze-audio':
                content_type=self.headers.get('Content-Type','')
                match=re.search(r'boundary=(?:"([^"]+)"|([^;]+))',content_type)
                if not match: raise ValueError('Thiếu multipart boundary.')
                boundary=(match.group(1) or match.group(2)).encode(); body=self.rfile.read(n)
                parts={}
                for part in body.split(b'--'+boundary):
                    part=part.strip(b'\r\n')
                    if not part or part==b'--': continue
                    head,sep,value=part.partition(b'\r\n\r\n')
                    m=re.search(rb'Content-Disposition: form-data; name="([^"]+)"(?:; filename="([^"]*)")?',head,re.I)
                    if m and sep: parts[m.group(1).decode()]={'filename':(m.group(2) or b'voice.wav').decode(),'data':value[:-2] if value.endswith(b'\r\n') else value}
                if 'audio' not in parts: raise ValueError('Thiếu file voice.')
                if len(parts['audio']['data'])>500*1024*1024: raise ValueError('File voice tối đa 500 MB.')
                temp=VIDEO_DATA/(uuid.uuid4().hex+'.audio'+Path(parts['audio']['filename']).suffix)
                try:
                    temp.write_bytes(parts['audio']['data'])
                    scenes=compact_scenes(transcribe_audio(temp))
                    return self.reply({'scenes':scenes,'count':len(scenes)},200)
                finally: temp.unlink(missing_ok=True)
            if path == '/api/render-video':
                content_type = self.headers.get('Content-Type','')
                if not content_type.startswith('multipart/form-data'): raise ValueError('Yêu cầu multipart/form-data.')
                boundary_match = re.search(r'boundary=(?:"([^"]+)"|([^;]+))',content_type)
                if not boundary_match: raise ValueError('Thiếu multipart boundary.')
                boundary=(boundary_match.group(1) or boundary_match.group(2)).encode()
                body=self.rfile.read(n)
                form={}
                for part in body.split(b'--'+boundary):
                    if not part or part in (b'--\r\n',b'--'): continue
                    part=part.strip(b'\r\n')
                    head,sep,value=part.partition(b'\r\n\r\n')
                    if not sep: continue
                    disposition=re.search(rb'Content-Disposition: form-data; name="([^"]+)"(?:; filename="([^"]*)")?',head,re.I)
                    if not disposition: continue
                    key=disposition.group(1).decode(); filename=disposition.group(2)
                    value=value[:-2] if value.endswith(b'\r\n') else value
                    entry={'filename':filename.decode() if filename else None,'data':value}
                    form.setdefault(key,[]).append(entry)
                class Upload:
                    def __init__(self,entry): self.filename=entry['filename']; self.file=__import__('io').BytesIO(entry['data'])
                for key,entries in list(form.items()):
                    if entries[0]['filename'] is None: form[key]=entries[0]['data'].decode()
                    else:
                        uploads=[Upload(entry) for entry in entries]
                        form[key]=uploads if len(uploads)>1 else uploads[0]
                audio_upload=form.get('audio')
                if audio_upload is None: raise ValueError('Thiếu file voice.')
                if isinstance(audio_upload,list): audio_upload=audio_upload[0] if audio_upload else None
                if audio_upload is None: raise ValueError('Thiếu file voice.')
                if len(audio_upload.file.getvalue())>500*1024*1024: raise ValueError('File voice tối đa 500 MB.')
                project = VIDEO_DATA / uuid.uuid4().hex
                project.mkdir()
                try:
                    if 'audio' not in form: raise ValueError('Thiếu file voice.')
                    audio_item = audio_upload
                    audio_name = Path(audio_item.filename or 'voice.wav').name
                    audio_name = re.sub(r'[^\w.-]','_',audio_name)
                    audio_path = project / audio_name
                    audio_path.write_bytes(audio_item.file.read())
                    scenes = compact_scenes(json.loads(form.get('scenes','[]')))
                    images = form.get('images',[])
                    if not isinstance(images,list): images=[images]
                    scene_assets = {}
                    for field in form.keys():
                        if field.startswith('scene-image-'):
                            item=form[field]; scene_assets[int(field.rsplit('-',1)[1])]=item
                    image_paths=[]
                    for i,item in enumerate(images):
                        name=re.sub(r'[^\w.-]','_',Path(item.filename or f'image-{i}.jpg').name)
                        dest=project/f'background-{i}{Path(name).suffix or ".jpg"}';dest.write_bytes(item.file.read());image_paths.append(dest.name)
                    for i,item in scene_assets.items():
                        name=re.sub(r'[^\w.-]','_',Path(item.filename or f'scene-{i}.jpg').name)
                        dest=project/f'scene-{i}{Path(name).suffix or ".jpg"}';dest.write_bytes(item.file.read());scene_assets[i]=dest.name
                    ratio=form.get('ratio','16:9')
                    dims={'16:9':(1280,720),'9:16':(720,1280),'1:1':(720,720)}
                    if ratio not in dims: raise ValueError('Tỷ lệ khung hình không hợp lệ.')
                    width,height=dims[ratio]
                    duration_result=subprocess.run([shutil.which('ffprobe') or 'ffprobe','-v','error','-show_entries','format=duration','-of','default=noprint_wrappers=1:nokey=1',str(audio_path)],capture_output=True,text=True,timeout=20)
                    duration=float(duration_result.stdout.strip()) if duration_result.returncode==0 else 10
                    if not scenes: scenes=[{'start':0,'end':duration,'text':''}]
                    each=duration/len(scenes)
                    theme=form.get('theme','cinematic')
                    colors={'cinematic':('#101312','#c4eba7'),'minimal':('#151719','#ffffff'),'warm':('#2b211b','#ffd6a0')}
                    bg,fg=colors.get(theme,colors['cinematic'])
                    chunks=[]
                    for i,scene in enumerate(scenes):
                        start=float(scene.get('start',each*i)); scene_end=float(scene.get('end',each*(i+1)))
                        start=max(0,min(duration,start)); scene_end=max(start+.1,min(duration,scene_end)); scene_duration=scene_end-start
                        asset=scene_assets.get(i) or (image_paths[i%len(image_paths)] if image_paths else None)
                        if not asset:
                            art_name=f'auto-scene-{i}.svg';(project/art_name).write_text(scene_art(str(scene.get('text','')),i),encoding='utf-8');asset=art_name
                        bg_html=f'<img class="bg" src="{html.escape(asset,quote=True)}">' if asset else ''
                        text=str(scene.get('text',''))
                        visual_end=float(scenes[i+1].get('start',scene_end)) if i+1<len(scenes) else duration
                        visual_end=max(scene_end,min(duration,visual_end))
                        chunks.append(f'<div class="scene clip" data-start="{start:.4f}" data-duration="{visual_end-start:.4f}" data-track-index="0">{bg_html}<div class="shade"></div></div>')
                        if text:
                            for cue in caption_cues(text,start,scene_end):
                                caption=html.escape(cue['text']).replace('\n','<br>')
                                chunks.append(f'<div class="caption clip" data-start="{cue["start"]:.4f}" data-duration="{cue["end"]-cue["start"]:.4f}" data-track-index="1"><div class="copy">{caption}</div></div>')
                    subtitle_size=max(16,min(96,int(form.get('subtitleSize','38'))))
                    subtitle_font=form.get('subtitleFont','Arial')
                    if subtitle_font not in ('Arial','Georgia','Verdana','Tahoma','Trebuchet MS','Times New Roman'): subtitle_font='Arial'
                    subtitle_color=form.get('subtitleColor','#ffffff')
                    if not re.fullmatch(r'#[0-9a-fA-F]{6}',subtitle_color): subtitle_color='#ffffff'
                    subtitle_y=max(4,min(30,int(form.get('subtitleY','8'))))
                    html_doc=f'''<!doctype html><html><head><meta charset="utf-8"><style>*{{box-sizing:border-box}}html,body,#stage{{margin:0;width:{width}px;height:{height}px;overflow:hidden}}#stage{{position:relative;background:{bg};color:{fg};font-family:Arial,sans-serif}}.scene,.caption{{position:absolute;inset:0;display:flex}}.scene{{align-items:center;justify-content:center}}.caption{{align-items:flex-end;justify-content:center;padding:0 8% {subtitle_y}%}}.bg,.shade{{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}}.shade{{background:linear-gradient(0deg,rgba(0,0,0,.56),rgba(0,0,0,.02) 58%,rgba(0,0,0,.18))}}.copy{{position:relative;z-index:2;max-width:92%;padding:8px 15px;border-radius:9px;background:rgba(7,9,14,.68);color:{subtitle_color};text-align:center;font-family:{subtitle_font},sans-serif;font-size:{subtitle_size}px;font-weight:600;line-height:1.25;letter-spacing:.1px;text-shadow:0 2px 8px rgba(0,0,0,.8);white-space:normal;overflow-wrap:anywhere}}audio{{display:none}}</style></head><body><div id="stage" data-composition-id="voice-video" data-start="0" data-width="{width}" data-height="{height}">{''.join(chunks)}<audio class="clip" data-start="0" data-duration="{duration:.4f}" data-track-index="2" src="{html.escape(audio_name,quote=True)}"></audio></div></body></html>'''
                    (project/'index.html').write_text(html_doc,encoding='utf-8')
                    cli=['npx.cmd' if os.name=='nt' else 'npx','--yes','hyperframes','render','--fps','8','--quality','draft','--output','voice-studio.mp4']
                    render_timeout=max(1800,min(7200,int(duration*40+600)))
                    try:
                        result=subprocess.run(cli,cwd=project,capture_output=True,text=True,timeout=render_timeout,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                    except subprocess.TimeoutExpired:
                        raise ValueError(f'Render quá thời gian {render_timeout//60} phút. Hãy thử voice ngắn hơn hoặc hạ độ dài nội dung.')
                    if result.returncode:
                        raise ValueError(('HyperFrames render thất bại: '+(result.stderr or result.stdout)[-1200:]).strip())
                    candidates=sorted(project.glob('*.mp4'),key=lambda p:p.stat().st_mtime,reverse=True)
                    if not candidates: raise ValueError('HyperFrames hoàn tất nhưng không tạo thấy MP4.')
                    output_id=uuid.uuid4().hex; output=VIDEO_DATA/(output_id+'.mp4');shutil.copy2(candidates[0],output)
                    return self.reply({'url':'/video-output/'+output.name,'id':output_id},201)
                finally:
                    shutil.rmtree(project,ignore_errors=True)
            if path == '/api/settings':
                if self.headers.get('X-Studio') != '1': raise ValueError('Yêu cầu không hợp lệ.')
                if not 0<n<=100_000: raise ValueError('Cấu hình không hợp lệ.')
                d=json.loads(self.rfile.read(n)); received=n
                keys={'META_APP_ID','META_APP_SECRET','META_GRAPH_VERSION','TIKTOK_CLIENT_KEY','TIKTOK_CLIENT_SECRET'}
                stored={k:str(v).strip()[:2000] for k,v in d.items() if k in keys and isinstance(v,str) and v.strip()}
                subtitle=d.get('SUBTITLE_SETTINGS')
                if isinstance(subtitle,dict):
                    font=subtitle.get('font','Arial');color=subtitle.get('color','#ffffff');ratio=subtitle.get('ratio','16:9')
                    if font not in ('Arial','Georgia','Verdana','Tahoma','Trebuchet MS','Times New Roman'): font='Arial'
                    if not re.fullmatch(r'#[0-9a-fA-F]{6}',str(color)): color='#ffffff'
                    if ratio not in ('16:9','9:16','1:1'): ratio='16:9'
                    stored['SUBTITLE_SETTINGS']={'font':font,'size':max(16,min(64,int(subtitle.get('size',30)))),'color':color,'y':max(4,min(25,int(subtitle.get('y',8)))),'ratio':ratio,'sample':str(subtitle.get('sample',''))[:2000]}
                current={}
                try: current=json.loads((DATA/'social-config.json').read_text(encoding='utf-8'))
                except (OSError,ValueError): pass
                for k in keys:
                    if d.get('clear_'+k.lower()): current.pop(k,None)
                current.update(stored)
                (DATA/'social-config.json').write_text(json.dumps(current,ensure_ascii=False,indent=2),encoding='utf-8')
                return self.reply({'saved':True})
            if path in ('/api/social/publish/facebook','/api/social/publish/tiktok','/api/social/disconnect'):
                if not 0<n<=2_000_000: raise ValueError('Yêu cầu không hợp lệ.')
                d=json.loads(self.rfile.read(n));received=n
                if path=='/api/social/disconnect':
                    provider=d.get('provider')
                    if provider not in ('facebook','tiktok'): raise ValueError('Tài khoản không hợp lệ.')
                    accounts=social_accounts();accounts.pop(provider,None);save_social_accounts(accounts)
                    return self.reply({'disconnected':provider})
                if not d.get('consent'): raise ValueError('Xác nhận đồng ý gửi video lên nền tảng trước khi đăng.')
                caption=str(d.get('caption','')).strip()
                if path.endswith('/facebook'):
                    result=publish_facebook(str(d.get('video','')),str(d.get('page','')),caption)
                else:
                    result=publish_tiktok(str(d.get('video','')),caption,str(d.get('privacy','')))
                return self.reply(result,201)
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
                audio_name = str(d.get('name','')).strip()[:120]
                if style not in STYLES: raise ValueError('Phong cách kể không hợp lệ.')
                if not 1 <= len(text) <= 200000: raise ValueError('Nhập từ 1 đến 200.000 ký tự.')
                if not audio_name: raise ValueError('Dat ten cho file am thanh truoc khi tao.')
                if any(t['status'] in ['queued','running'] for t in TASKS.values()): raise ValueError('Đang tạo giọng, vui lòng chờ tác vụ hiện tại.')
                tid = uuid.uuid4().hex; TASKS[tid] = {'status':'queued','progress':0,'done':0,'total':len(split_text_for_style(text,style))}
                threading.Thread(target=generate,args=(tid,d['voice'],text,style,audio_name),daemon=True).start()
                return self.reply({'id':tid},202)
            if path == '/api/stories':
                title = str(d.get('title','')).strip()[:120]
                story_text = str(d.get('text','')).strip()
                if not title or not 1 <= len(story_text) <= 200000: raise ValueError('Nhập tên truyện và nội dung từ 1 đến 200.000 ký tự.')
                stories = saved_stories(); story = {'id':uuid.uuid4().hex,'title':title,'text':story_text,'updated_at':time.time()}
                stories.insert(0,story); write_saved_stories(stories[:500])
                return self.reply(story,201)
            if path == '/api/stories/delete':
                story_id = str(d.get('id',''))
                stories = saved_stories(); kept = [story for story in stories if story.get('id') != story_id]
                if len(kept) == len(stories): raise ValueError('Không tìm thấy truyện đã lưu.')
                write_saved_stories(kept); return self.reply({'deleted':True})
            if path == '/api/audio/delete':
                audio_id = str(d.get('id',''))
                if not re.fullmatch('[a-f0-9]{32}',audio_id): raise ValueError('Mã âm thanh không hợp lệ.')
                audio = DATA / (audio_id + '.wav')
                if not audio.is_file(): raise ValueError('Không tìm thấy file âm thanh đã lưu.')
                audio.unlink(); (DATA/(audio_id+'.json')).unlink(missing_ok=True); return self.reply({'deleted':True})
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
