![SmartLab App · Camera, nhận diện người và lịch sử hiện diện](.github/assets/cover.png)

<p align="center">
  <a href="https://github.com/k19tvan/smartlab-app/actions/workflows/ci.yml"><img src="https://github.com/k19tvan/smartlab-app/actions/workflows/ci.yml/badge.svg?branch=main" alt="Kiểm thử ứng dụng trên main"></a>
  <a href="#quickstart">Chạy thử</a> ·
  <a href="#flow">Kiến trúc</a> ·
  <a href="#api">API</a> ·
  <a href="#test">Kiểm thử</a> ·
  <a href="docs/operations.md">Vận hành ↗</a>
</p>

# SmartLab App

Ứng dụng web giám sát số người trong phòng từ camera RTSP. **Core** gửi ảnh tới API YOLO, lưu lịch sử theo giây và phục vụ nhiều trình duyệt từ cùng một luồng. **Recorder** ghi video độc lập để người dùng xem lại thời điểm xuất hiện đỉnh trên biểu đồ.

[![Camera trực tiếp trên giao diện SmartLab với bảy khung nhận diện](.github/assets/camera.jpg)](.github/assets/camera.jpg)

| [Phân tích hiện diện · mở toàn màn hình](.github/assets/analytics.png) | [Xem lại · mở toàn màn hình](.github/assets/playback.jpg) |
| :---: | :---: |
| [![Biểu đồ hiện diện trong 24 giờ](.github/assets/trend.png)](.github/assets/analytics.png) | [![Trình phát video và thanh chọn thời điểm](.github/assets/playback.jpg)](.github/assets/playback.jpg) |
| Chọn khoảng thời gian, đọc xu hướng và xuất CSV. | Chọn thời điểm để đối chiếu với video đã ghi. |

<sub>Ảnh chụp từ giao diện SmartLab. YOLO26x phát hiện 7 người trong cảnh phòng lab do AI tạo. Lịch sử, video phát lại và chỉ số vận hành dùng dữ liệu mô phỏng. Các ảnh này không chứa hình người từ camera thật.</sub>

<a id="quickstart"></a>
## Chạy thử bằng Docker Compose

Cần Git, Python 3.11 trở lên và Docker với Compose v2 hỗ trợ `!override`. Chạy các lệnh từ thư mục gốc của repo.

```bash
git clone https://github.com/k19tvan/smartlab-app.git
cd smartlab-app
```

### A. Kiểm tra tích hợp khi chưa có camera

```bash
python3 ops/compose_check.py . --config-only
python3 ops/compose_check.py .
```

[Chương trình kiểm tra](ops/compose_check.py) lấy mã từ commit `HEAD`, tạo một project Compose tạm, phát hình thử bằng FFmpeg và dùng API YOLO giả lập. Chương trình tự dọn môi trường khi kết thúc. Muốn xem Web liên tục trên trình duyệt, dùng cách B.

### B. Chạy giao diện với camera và YOLO

Máy Docker cần có đường mạng tới camera và API suy luận. Chuẩn bị [cấu hình mẫu](.env.example) rồi điền các giá trị thật trong `.env` trên máy triển khai.

```bash
test -e .env || cp .env.example .env
```

| Biến | Cách cấu hình |
| --- | --- |
| `CAMERA_RTSP_URL` | URL RTSP đầy đủ của luồng được phép sử dụng. MediaMTX kết nối qua TCP |
| `YOLO_API_URL` | URL đầy đủ của endpoint nhận JPEG, ví dụ `https://inference.example.org/v1/detect` |
| `YOLO_API_KEY` | Khóa Bearer do dịch vụ suy luận cấp |
| `YOLO_API_TIMEOUT` | Thời gian chờ mỗi lần gọi, mặc định 2 giây |
| `INFERENCE_FPS` | Trần số ảnh gửi đi mỗi giây, mặc định 2, lớn hơn 0 và tối đa 10 |

> [!IMPORTANT]
> [Compose](docker-compose.yaml) xuất bản cổng `8080` trên các giao diện mạng của host. Khi chỉ xem trên máy cá nhân, đổi ánh xạ thành `127.0.0.1:8080:8080` trước khi khởi động. Nếu cần chia sẻ, giới hạn mạng và đặt lớp xác thực trước Web. Giữ `.env` cùng thông tin camera ngoài Git.

```bash
docker compose config --quiet
docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:8080/api/status
```

Mở [SmartLab trên máy chạy Docker](http://127.0.0.1:8080/). Kiểm tra hình đang chuyển động, số đếm và clip đầu tiên sau khi Recorder hoàn tất một đoạn khoảng 30 giây. Dừng bằng `docker compose down` để giữ các volume dữ liệu.

<a id="flow"></a>
## Một luồng camera phục vụ nhiều người xem

```mermaid
flowchart LR
  C["Camera RTSP"] --> R["MediaMTX"]
  R --> B["Core · Python và OpenCV"]
  R --> F["Recorder · FFmpeg"]
  B -->|JPEG| Y["API YOLO"]
  Y -->|JSON| B
  B --> S[("SQLite")]
  F --> V[("MP4")]
  V -->|Chỉ đọc| B
  B -->|HTTP · 7474| W["Web · Nginx"]
  W -->|8080| U["Trình duyệt"]
```

| Thành phần | Trách nhiệm |
| --- | --- |
| [Web](frontend/) | HTML, CSS, JavaScript và ECharts. Nginx phục vụ giao diện, chuyển tiếp API, MJPEG và MP4 |
| [Relay](docker-compose.yaml) | MediaMTX duy trì một phiên tới camera. Core và Recorder đọc từ `rtsp://relay:8554/cam` |
| [Core](backend/app/) | Đọc khung hình, gọi YOLO, vẽ khung, tính trung vị 5 giây và ghi mẫu lịch sử mỗi giây |
| [Recorder](recorder/) | FFmpeg ghi MP4 thành từng đoạn khoảng 30 giây, dọn theo thời điểm kết thúc clip |
| [Backup](backup/) | Image cho tác vụ sao lưu định kỳ trên cụm. Khi chạy cục bộ, dùng [script sao lưu](ops/backup.sh) |

**Dung lượng.** Volume `history` chứa `/data/history/history.sqlite3`. Lịch sử hiện chưa có hạn xóa tự động. Volume `recordings` chứa video trong `/data/recordings`, giữ 72 giờ. Ở tốc độ trung bình 1 Mbit/s, phần video cần khoảng 32,4 GB, chưa gồm chi phí lưu trữ phụ và dung lượng dự phòng.

<a id="api"></a>
## Hợp đồng API

### Từ Core đến dịch vụ suy luận

[Trình khách YOLO](backend/app/yolo_client.py) gửi `POST` với `Content-Type: image/jpeg` và `Authorization: Bearer <key>`. Body chứa trực tiếp các byte JPEG. Core thu nhỏ ảnh có chiều rộng trên 1.280 px rồi ánh xạ tọa độ kết quả về ảnh gốc.

```json
{
  "boxes": [
    {"xyxy": [120, 85, 288, 462], "confidence": 0.94, "class_id": 0}
  ],
  "count": 1,
  "inference_ms": 18.6
}
```

Nếu có `count`, giá trị này phải bằng tổng số phần tử trong `boxes` trước khi lọc. Core chỉ giữ lớp người `class_id = 0`. Khi gặp lỗi, worker đợi và thử lại bằng khung hình mới. Sau 3 giây thiếu kết quả hợp lệ, Web vẫn có thể hiển thị hình gốc ở trạng thái `degraded`.

| Kết quả | Ý nghĩa khi phân tích |
| --- | --- |
| `0` | Mẫu hợp lệ, mô hình không phát hiện người |
| `null` | Thiếu số đếm hợp lệ, cần kiểm tra camera và YOLO |
| Thiếu hẳn bản ghi | Kiểm tra tiến trình Core, SQLite và hàng đợi ghi |

### Từ trình duyệt đến Web

| GET | Dữ liệu trả về |
| --- | --- |
| `/healthz` · `/api/status` | Kiểm tra Web và đọc trạng thái camera, suy luận, ghi lịch sử |
| `/stream.mjpg` · `/snapshot.jpg` | Luồng xem trực tiếp hoặc một khung hình |
| `/api/history/meta` · `/api/history` | Phạm vi dữ liệu và chuỗi tổng hợp để vẽ biểu đồ |
| `/api/history/rows` · `/api/history/export.csv` | Bản ghi phân trang và tệp CSV |
| `/api/recordings` | Danh sách đoạn video dạng `[startMs, endMs]` |
| `/recordings/<start>-<end>.mp4` | Tệp MP4 hỗ trợ HTTP Range, trả `206` với khoảng hợp lệ và `416` khi vượt cuối tệp |

Lịch sử dùng Unix timestamp theo **giây**, lấy từ `start` đến trước `end`. Chỉ mục và tên tệp video dùng **mili giây**. Ví dụ lấy 10 phút gần nhất trên Bash.

```bash
base=http://127.0.0.1:8080
end=$(date +%s)
curl -fsS "$base/api/history?start=$((end-600))&end=$end&max_points=120"
curl -fsS "$base/api/recordings"
```

Core dành riêng `/livez`, `/readyz` và `/metrics` cho mạng nội bộ. Nginx trả `404` cho các đường dẫn này.

<a id="test"></a>
## Kiểm thử và chẩn đoán

Dùng Python 3.11+, Node.js 22 và Bash. Hai lệnh cuối cần Web đang chạy, `curl`, YOLO hoạt động và ít nhất 60 giây video đã ghi xong.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt
PYTHONPATH=backend python -m unittest discover -s tests -v
node --test tests/test_playback.js
bash tests/test-release-config.sh

ops/smoke.sh http://127.0.0.1:8080 --require-recordings
python ops/check_continuity.py check http://127.0.0.1:8080 --seconds 60
```

- **Camera báo 453.** Kiểm tra có tiến trình nào khác đang đọc trực tiếp từ camera giới hạn một phiên hay không.
- **Hình vẫn chạy nhưng số đếm mất.** So sánh `yolo_request_ms` với `inference_ms` để tách thời gian mã hóa và truyền ảnh khỏi thời gian xử lý mô hình.
- **Biểu đồ có khoảng trống.** Xem `pending_samples` và `dropped_samples` trong `/api/history/meta`. Hàng đợi giữ tối đa 120 mẫu, mất phần chưa commit nếu tiến trình dừng đột ngột. Hệ thống giữ nguyên khoảng trống.
- **Thiếu clip.** Kiểm tra trạng thái Recorder, quyền ghi, dung lượng và tuổi clip cuối qua `smartlab_last_clip_age_seconds`.

## Phát hành độc lập từng dịch vụ

[GitHub Actions](.github/workflows/ci.yml) kiểm thử, build image và chạy Compose. Trên `main`, CI dùng AWS OIDC để đẩy image của dịch vụ thay đổi lên Amazon ECR. Mỗi digest mới có một PR Staging riêng trong [smartlab-gitops](https://github.com/k19tvan/smartlab-gitops) (cần quyền truy cập). Production nhận lại digest đã kiểm chứng.

[Tổng quan SmartLab](https://github.com/k19tvan/SmartLab) · [Kiểm tra khi phát hành, khôi phục nhánh và sao lưu SQLite](docs/operations.md) · [Bộ kiểm thử](tests/)
