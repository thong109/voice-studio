const $=s=>document.querySelector(s);
let selected=null;
function size(bytes){return bytes<1024*1024?(bytes/1024).toFixed(1)+' KB':(bytes/1024/1024).toFixed(2)+' MB'}
$('#audioFile').onchange=()=>{
 selected=$('#audioFile').files[0]||null;
 $('#result').hidden=true;$('#compressStatus').textContent='';
 if(selected&&!$('#outputName').value.trim())$('#outputName').value=selected.name.replace(/\.[^.]+$/,'');
 $('#fileInfo').textContent=selected?`${selected.name} · ${size(selected.size)}`:'Chọn WAV, MP3, M4A, FLAC hoặc định dạng audio khác.';
};
$('#compress').onclick=async()=>{
 const button=$('#compress');
 try{
  if(!selected)throw Error('Chọn file âm thanh trước.');
  if(!$('#outputName').value.trim())throw Error('Nhập tên cho file sau khi nén.');
  if(selected.size>500*1024*1024)throw Error('File tối đa 500 MB.');
  button.disabled=true;$('#compressStatus').textContent='Đang nén audio…';$('#result').hidden=true;
  const response=await fetch('/api/compress?bitrate='+encodeURIComponent($('#bitrate').value),{method:'POST',headers:{'Content-Type':selected.type||'application/octet-stream','X-Studio':'1'},body:selected});
  const data=await response.json();if(!response.ok)throw Error(data.error||'Không nén được file.');
  $('#preview').src=data.url;$('#download').href=data.url;
  const safeName=$('#outputName').value.trim().replace(/[<>:"/\\|?*\x00-\x1f]/g,'_').replace(/[. ]+$/,'').slice(0,150)||'audio-compressed';
  $('#download').download=safeName+'.mp3';
  const saved=data.original_size-data.compressed_size,percent=Math.max(0,Math.round(saved/data.original_size*100));
  $('#sizeResult').textContent=`${size(data.original_size)} → ${size(data.compressed_size)} · ${saved>0?'giảm '+percent+'%':'file sau nén lớn hơn file gốc'}`;
  $('#result').hidden=false;$('#compressStatus').textContent='Nén xong.';
 }catch(e){$('#compressStatus').textContent=e.message}finally{button.disabled=false}
};
