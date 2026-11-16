const $=s=>document.querySelector(s);
function paragraphs(text){return text.replace(/\r/g,'').split(/\n\s*\n+/).map(p=>p.split('\n').map(line=>line.trim()).filter(Boolean).join(' ')).filter(Boolean)}
function apply(mode){const parts=paragraphs($('#storyInput').value);if(!parts.length){$('#storyOutput').value='';$('#storyStatus').textContent='Hãy dán truyện gốc vào ô bên trái.';return}let out,message;if(mode==='join') {out=parts.join('\n');message='Đã nối các đoạn gần nhau thành các dòng liên tiếp.'}else{out=parts.join(' ');message='Đã gộp toàn bộ truyện thành một đoạn.'}$('#storyOutput').value=out;$('#storyStatus').textContent=message}
$('#formatStory').onclick=()=>apply('join');$('#flattenStory').onclick=()=>apply('flat');
$('#clearStory').onclick=()=>{$('#storyInput').value='';$('#storyOutput').value='';$('#storyStatus').textContent='Đã xóa nội dung.'};
$('#copyStory').onclick=async()=>{try{await navigator.clipboard.writeText($('#storyOutput').value);$('#storyStatus').textContent='Đã sao chép bản đã chỉnh.'}catch{$('#storyOutput').focus();$('#storyOutput').select();$('#storyStatus').textContent='Đã chọn văn bản; nhấn Ctrl+C để sao chép.'}};
$('#sendToVoice').onclick=()=>{const value=$('#storyOutput').value;if(!value.trim()){ $('#storyStatus').textContent='Hãy bấm một nút chỉnh sửa để tạo bản kết quả.';return}sessionStorage.setItem('voiceStoryDraft',value);location.href='/'};
