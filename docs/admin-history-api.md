# Admin API: ประวัติการ OCR และสรุปรายวัน

เก็บประวัติทุกงานไว้ถาวร ไม่ลบ ในไฟล์ `history.sqlite` บน volume เดียวกับคิว (ตั้ง path เองได้ด้วย `V2_HISTORY_DB`)
**ไม่เก็บ** เนื้อไฟล์และผลที่อ่านได้ **เก็บ** ชื่อไฟล์ ขนาด จำนวนหน้า prompt การตั้งค่า เวลา สถานะ error และผลตรวจยอด

ทุก request ต้องใช้ **admin key** (`V2_ADMIN_KEYS`) ใน header `X-API-Key` ส่วน key ของผู้ใช้ทั่วไปเรียกไม่ได้ (401)

Base URL: `http://qutlbatsxg1xrxdmvhads3dc.161.82.236.14.sslip.io`

## 1. รายการประวัติ (ใหม่สุดก่อน)

`GET /api/v2/admin/history`

| Query | ค่า | หมายเหตุ |
|---|---|---|
| `date_from`, `date_to` | `YYYY-MM-DD` | วันตามเวลาไทย (Asia/Bangkok) |
| `status` | `queued` `running` `cancelling` `completed` `failed` `cancelled` `rejected` | `rejected` = ถูกปฏิเสธตอนอัปโหลด |
| `limit` | 1-1000 (ค่าเริ่มต้น 100) | |
| `offset` | 0 ขึ้นไป | ใช้แบ่งหน้า |

```bash
curl 'http://qutlbatsxg1xrxdmvhads3dc.161.82.236.14.sslip.io/api/v2/admin/history?date_from=2026-12-01&status=failed&limit=50' \
  --header 'X-API-Key: <admin-key>'
```

```json
{"total": 12, "limit": 50, "offset": 0, "items": [ { ...record... } ]}
```

## 2. รายละเอียด 1 งาน

`GET /api/v2/admin/history/{job_id}`

```json
{
  "job_id": "9f1c...", "status": "completed",
  "submitted_at_iso": "2026-12-07T16:56:52+07:00", "started_at_iso": "...", "finished_at_iso": "...",
  "queue_wait_s": 0.01, "processing_s": 40.75, "attempts": 1,
  "file_name": "inv.pdf", "file_type": "pdf", "file_bytes": 959393, "page_count": 1, "has_text_layer": false,
  "speed": "fast", "include_evidence": false, "prompt_mode": "structured", "prompt_chars": 606, "prompt": "อ่านใบกำกับภาษี ...",
  "pages_returned": 1, "failed_pages": 0, "warnings_count": 0, "null_values": 4,
  "sum_checks": 1, "sum_checks_ok": 1,
  "error_code": null, "error_detail": null,
  "version": "afe96b4", "model": "qwen3-vl:8b-instruct"
}
```

| Field | ความหมาย |
|---|---|
| `status` | สถานะล่าสุดของงาน |
| `queue_wait_s` / `processing_s` | เวลารอคิว / เวลาประมวลผล (วินาที) |
| `has_text_layer` | `true` = PDF ดิจิทัล, `false` = ภาพสแกน |
| `prompt_mode` | `plain` (ภาษาพูด), `structured` (มีโครงสร้าง JSON), `invalid` (โครงสร้างผิด) |
| `failed_pages` | หน้าที่อ่านไม่สำเร็จ |
| `null_values` | จำนวนช่องที่ได้ `null` (อ่านไม่ได้หรือไม่แน่ใจ) |
| `sum_checks` / `sum_checks_ok` | จำนวนหน้าที่ตรวจยอดได้ / ผ่าน (ผลรวม `items[].amount` = `total_amount`, `subtotal` หรือ `summary.total_amount`) |
| `error_code` | เช่น `invalid_document`, `invalid_requested_structure`, `upload_too_large`, `v2_queue_full`, `all_pages_failed`, `worker_interrupted`, `internal_error` |
| `error_detail` | รายละเอียด error เต็ม เช่น หน้าที่ล้มและเหตุผล |
| `client` | 12 ตัวแรกของ hash ของ API key ที่ส่งงาน (ไม่ใช่ตัว key) |

## 3. สรุปรายวัน

`GET /api/v2/admin/summary/daily?date_from=&date_to=`

```json
{
  "timezone": "Asia/Bangkok",
  "days": [{
    "date": "2026-12-07", "jobs": 5, "pages": 12,
    "completed": 3, "failed": 0, "cancelled": 0, "rejected": 2, "in_progress": 0, "failed_pages": 0,
    "error_rate": 0.0,
    "avg_seconds_per_page": 12.37, "avg_queue_wait_s": 0.0,
    "sum_checks": 11, "sum_checks_ok": 10, "sum_check_pass_rate": 0.9091
  }]
}
```

| Field | วิธีคิด |
|---|---|
| `error_rate` | `failed / (completed + failed)` ไม่นับ `rejected` และ `cancelled` |
| `avg_seconds_per_page` | เวลาประมวลผลรวม / จำนวนหน้า เฉพาะงานที่ `completed` |
| `sum_check_pass_rate` | `sum_checks_ok / sum_checks` ใช้ติดตามความแม่นยำของตัวเลขระยะยาว |

## หมายเหตุ
- เวลาที่เก็บเป็น epoch (UTC) ส่วน field `*_iso` และการแบ่งวันใช้เวลาไทย
- ถ้าบันทึกประวัติไม่สำเร็จ OCR ยังทำงานต่อตามปกติ และระบบเขียน error ลง log ของ container
- ประวัติเริ่มนับตั้งแต่วันที่ deploy ฟีเจอร์นี้

---

## ไฟล์ที่ผู้ใช้อัปโหลด (เก็บแยกตามวัน)

ระบบเก็บไฟล์ทุกไฟล์ที่ส่งเข้า `POST /api/v2/extract` ไว้ (ยกเว้นไฟล์ที่ถูกปฏิเสธก่อนเข้าคิว) เพื่อนำเอกสารที่มีปัญหามาทดสอบซ้ำ
แยกโฟลเดอร์ตามวัน (เวลาไทย) พร้อมไฟล์ `.json` ที่มีชื่อไฟล์เดิม prompt ตัวเลือก สถานะ error และผลลัพธ์

```
/var/lib/invoice-queue/uploads/            (บน host: /var/lib/docker/volumes/qq93e4cihciq9yfh9lowigaa_invoice-queue/_data/uploads/)
  2026-12-10/
    <job_id>.pdf
    <job_id>.json
```

| Endpoint | ใช้ทำอะไร |
|---|---|
| `GET /api/v2/admin/files` | รายการวันที่มีไฟล์ จำนวนไฟล์ และขนาดรวม |
| `GET /api/v2/admin/files?date=2026-12-10&status=failed` | ไฟล์ของวันนั้น (กรองสถานะได้: queued, running, completed, failed, cancelled) |
| `GET /api/v2/admin/files/{job_id}` | ดาวน์โหลดไฟล์ต้นฉบับ (ชื่อไฟล์เดิม) |
| `GET /api/v2/admin/files/{job_id}/meta` | prompt, ตัวเลือก, สถานะ, error และผลลัพธ์ของงานนั้น |

ทุกเส้นต้องใช้ admin key (`X-API-Key` ที่อยู่ใน `V2_ADMIN_KEYS`)

```bash
curl -H "X-API-Key: $ADMIN_KEY" "$BASE_URL/api/v2/admin/files?date=2026-12-10&status=failed"
curl -H "X-API-Key: $ADMIN_KEY" -OJ "$BASE_URL/api/v2/admin/files/<job_id>"
```

| Env | ค่าเริ่มต้น | ความหมาย |
|---|---|---|
| `V2_UPLOAD_STORE` | `1` | `0` = ไม่เก็บไฟล์ |
| `V2_UPLOAD_DIR` | `<โฟลเดอร์คิว>/uploads` | ที่เก็บ |
| `V2_UPLOAD_RETENTION_DAYS` | `0` | เก็บกี่วัน (`0` = เก็บตลอด) |

ไฟล์เหล่านี้เป็นเอกสารของลูกค้า สิทธิ์ไฟล์เป็น 0600 (อ่านได้เฉพาะ service) ปริมาณช่วงที่ผ่านมาประมาณ 70–370 MB ต่อวัน
