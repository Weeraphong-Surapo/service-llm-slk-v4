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
