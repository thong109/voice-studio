# Voice Studio — Clone giọng từ video, chạy cục bộ

Ứng dụng web tiếng Việt dùng VieNeu và ONNX CPU. Đưa video vào, chọn đoạn giọng, đặt tên, rồi dùng giọng đã lưu để đọc văn bản. Không cần API key hoặc tài khoản dịch vụ trả phí.

## Tính năng

- Lấy mẫu từ video hoặc âm thanh tối đa 500 MB; chọn mốc bắt đầu và độ dài mẫu 3–8 giây.
- Thư viện giọng: nghe mẫu, đổi tên, xóa (chuyển vào `data/trash/`).
- Dán văn bản hoặc mở file TXT, tối đa 200.000 ký tự.
- Chia đoạn tự động, thanh tiến độ, ghép kết quả thành WAV tải về.
- Lưu từng đoạn để dùng tiếp khi gửi lại cùng nội dung, giọng và phong cách sau khi bị ngắt.
- Sáu cách kể: tự nhiên, truyện ma, tiểu thuyết, tâm sự, thiếu nhi, tin tức.

Các cách kể điều chỉnh tốc độ và khoảng nghỉ giữa các đoạn. Cảm xúc và ngữ điệu chủ yếu phụ thuộc mẫu gốc; không phải mô hình điều khiển cảm xúc bằng chỉ dẫn. Chưa tự tách nhiều người nói hoặc loại nhạc nền. Nên chọn mẫu sạch, chỉ một người nói và sử dụng giọng bạn có quyền dùng.

## Chạy trên Windows

1. Cài **Python 3.12**, bật **Add Python to PATH**.
2. Cài **FFmpeg** và thêm thư mục chứa `ffmpeg.exe` vào PATH. Có thể dùng `winget install Gyan.FFmpeg`, sau đó mở lại terminal.
3. Mở `CHAY-CLONE-VOICE.cmd`.
4. Truy cập **http://127.0.0.1:3211**. Giữ cửa sổ ứng dụng chạy trong lúc sử dụng.

Lần đầu cần mạng để cài thư viện và tải các mô hình. Những lần sau dùng model đã cache; muốn chạy offline cần tải đủ model liên quan trước. Không cần GPU NVIDIA. Truyện dài chạy CPU có thể mất nhiều thời gian, nên chia theo chương và tránh để máy sleep.

## Chạy bằng terminal

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe server.py
```

Nếu cổng 3211 đang dùng cho ứng dụng cũ, đóng ứng dụng đó trước hoặc chạy cổng khác:

```powershell
.venv\Scripts\python.exe server.py --port 3212
```

Sau đó mở http://127.0.0.1:3212. Trên Linux/macOS, dùng `.venv/bin/python` và cài FFmpeg bằng trình quản lý gói của hệ điều hành. Launcher CMD dành cho Windows; chưa kiểm tra ứng dụng trên Linux/macOS.

## Cách chọn đoạn mẫu

Muốn lấy đoạn từ giây 2 đến giây 10: **Bắt đầu = 2**, **Độ dài mẫu = 8**. Mô hình chỉ dùng mẫu 3–8 giây, không cần gửi cả 30 giây giọng nói làm tham chiếu.

## Dữ liệu và mã nguồn

```text
server.py                 HTTP server và xử lý giọng
web/                      Giao diện, không cần npm/build
requirements.txt          Thư viện Python
CHAY-CLONE-VOICE.cmd       Cài và chạy trên Windows
data/                     Tự tạo khi chạy; được Git bỏ qua
```

Video gốc được xóa sau khi tách mẫu. Mẫu giọng, thư viện, đoạn đã tạo và WAV kết quả nằm trong `data/`. Mô hình được thư viện lưu trong cache Hugging Face của người dùng, ngoài mã nguồn. Thư mục này độc lập với xưởng phim và không kèm dữ liệu giọng từ dự án gốc.

## Đưa lên GitHub

Mở terminal **ngay trong thư mục `voice-studio`**, rồi chạy:

```powershell
git init
git add .
git status
git commit -m "Initial Voice Studio"
git branch -M main
git remote add origin https://github.com/USERNAME/REPOSITORY.git
git push -u origin main
```

Thay URL bằng repository của bạn. Kiểm tra `git status` trước khi commit: không đưa `data/`, `.venv/`, model, video hoặc giọng cá nhân lên GitHub. Đây là ứng dụng backend Python; **GitHub Pages không chạy được phần tạo giọng**. GitHub dùng để lưu/chia sẻ mã nguồn, ứng dụng chạy trên máy của người dùng.

## Nguồn và giấy phép

Mã nguồn kế thừa giấy phép MIT của dự án gốc, xem `LICENSE.md`. SDK và model: [VieNeu-TTS](https://github.com/pnnbao97/VieNeu-TTS). Các thư viện, model và FFmpeg có giấy phép riêng; không được phân phối trong repository này.
