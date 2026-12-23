# คู่มือการใช้งาน Extract API (OCR เอกสาร)

API สำหรับอ่านข้อมูลจากเอกสาร PDF หรือรูปภาพ (PNG/JPEG) ด้วย AI ตามคำสั่ง (prompt) ที่ผู้ใช้กำหนด
ระบบทำงานแบบ **ส่งงานเข้าคิว แล้วกลับมาดึงผล** รองรับผู้ใช้หลายคนส่งงานพร้อมกัน

---

## สารบัญ

1. [ภาพรวมการทำงาน](#1-ภาพรวมการทำงาน)
2. [การยืนยันตัวตน (API Key)](#2-การยืนยันตัวตน-api-key)
3. [Endpoints](#3-endpoints)
4. [การเขียน prompt](#4-การเขียน-prompt)
5. [รูปแบบผลลัพธ์](#5-รูปแบบผลลัพธ์) (รวม [mode=text สำหรับ RAG](#53-แบบ-c-modetext-ข้อความทั้งเอกสาร-สำหรับ-rag))
6. [ตัวอย่างโค้ด](#6-ตัวอย่างโค้ด)
7. [Error codes](#7-error-codes)
8. [ข้อจำกัดของระบบ](#8-ข้อจำกัดของระบบ)
9. [คำถามที่พบบ่อย](#9-คำถามที่พบบ่อย)

---

## 1. ภาพรวมการทำงาน

```
ส่งไฟล์ + prompt  ──►  POST /api/v2/extract              ──►  ได้ job_id (HTTP 202)
                         │
ดึงผลซ้ำทุก 3–10 วินาที ──►  GET  /api/v2/extract/{job_id}     ──►  queued → running → completed
                         │
(ถ้าต้องการ) ยกเลิก     ──►  POST /api/v2/extract/{job_id}/cancel
```

สถานะของงาน

| สถานะ | ความหมาย | ทำอะไรต่อ |
|---|---|---|
| `queued` | รอคิว | ดึงผลต่อ |
| `running` | กำลังประมวลผล | ดึงผลต่อ |
| `completed` | เสร็จแล้ว มี `result` | หยุดดึงผล |
| `failed` | ไม่สำเร็จ มี `error` | หยุดดึงผล |
| `cancelling` | กำลังยกเลิก (รอ AI ทำรอบปัจจุบันให้จบ) | ดึงผลต่อ |
| `cancelled` | ยกเลิกแล้ว | หยุดดึงผล |

---

## 2. การยืนยันตัวตน (API Key)

ทุก request ต้องแนบ header

```
X-API-Key: <your-api-key>
```

- ขอ API key ได้จากผู้ดูแลระบบ
- **งานจะผูกกับ key ที่ใช้ส่ง** ต้องใช้ key เดียวกันในการดึงผลและยกเลิกงาน ถ้าใช้ key อื่นจะได้ `404`
- เก็บ key ไว้ฝั่ง server เท่านั้น **ห้ามใส่ key ในโค้ดที่ทำงานบน browser หรือแอปมือถือ** และห้าม commit ลง git
- ถ้า key รั่ว ให้แจ้งผู้ดูแลเพื่อเปลี่ยน key ใหม่ทันที

---

## 3. Endpoints

Base URL

```
http://qutlbatsxg1xrxdmvhads3dc.161.82.236.14.sslip.io
```

> Swagger UI สำหรับทดลองยิง API: `{BASE_URL}/docs` (กดปุ่ม **Authorize** แล้วใส่ API key)

### 3.1 ส่งงาน

`POST /api/v2/extract` (Content-Type: `multipart/form-data`)

| Field | Type | บังคับ | ค่าเริ่มต้น | คำอธิบาย |
|---|---|---|---|---|
| `file` | file | ✓ | | PDF, PNG หรือ JPEG ขนาดไม่เกิน 100 MB และ PDF ไม่เกิน 500 หน้า (เกิน 20 หน้าระบบแบ่งอ่านทีละ 20 หน้าให้เอง ผลออกมาเหมือนอ่านรวดเดียว) |
| `prompt` | string | ✓ (ยกเว้น `mode=text` / `raw_text`) | | คำสั่งว่าต้องการอ่านอะไร ยาว 1–12000 ตัวอักษร |
| `mode` | `json` / `text` / `raw_text` | | `json` | `json` อ่านตาม prompt (เดิม), `text` ดึงข้อความทั้งเอกสารทีละหน้าพร้อมแบ่ง chunk สำหรับค้นหา/RAG (เช่น Qdrant) ดู [5.3](#53-แบบ-c-modetext-ข้อความทั้งเอกสาร-สำหรับ-rag), `raw_text` ข้อความเดียวกันแต่ไม่มี chunk (ไม่ได้ใช้ Qdrant) |
| `text_engine` | `ocr` / `vlm` | | `ocr` | ใช้กับ `mode=text`: `ocr` ใช้ข้อความในไฟล์ PDF ถ้ามี ไม่งั้นใช้ OCR (~1 วินาที/หน้า), `vlm` ให้ AI ถอดข้อความจากภาพสแกน (~15–40 วินาที/หน้า) |
| `chunk_size` | integer 0–8000 | | `1000` | ใช้กับ `mode=text`: จำนวนตัวอักษรสูงสุดต่อ chunk, `0` = ไม่แบ่ง chunk |
| `chunk_overlap` | integer 0–2000 | | `150` | ใช้กับ `mode=text`: ส่วนที่ซ้อนกันระหว่าง chunk (นับเป็นบรรทัดเต็ม ไม่เกินครึ่งของ `chunk_size`) |
| `thai_fix` | boolean | | `true` | ใช้กับ `mode=text` / `raw_text`: แก้คำไทยที่ OCR อ่านเพี้ยนด้วยพจนานุกรมไทยและฐานข้อมูลที่อยู่ (เช่น บรีษัท→บริษัท, จากัด→จำกัด, แขวงแสนดา 10150→แขวงแสมดำ) คำที่มีในพจนานุกรมจะไม่ถูกแก้ ข้อความจาก text layer ของ PDF ไม่ถูกแก้ `false` = ข้อความตามที่ OCR อ่าน |
| `include_evidence` | boolean | | `false` | แนบข้อมูลตรวจสอบที่มาของผล (ดู [5.2](#52-แบบ-b-ระบุโครงสร้าง-json)) |
| `speed` | `thorough` / `fast` / `adaptive` | | `thorough` | **ตอนนี้ server ทำงานแบบ `fast` เสมอ ไม่ว่าส่งค่าใด** (`V2_FORCE_FAST=1` ค่าเริ่มต้น; ตั้ง `0` เพื่อใช้ค่าที่ส่งมา) — `fast` **แนะนำ** เร็วที่สุด อ่านตารางรายการโดยตรงในรอบเดียว, `thorough` อ่านข้อความทั้งหน้าเพิ่มเพื่อตรวจตารางรายการที่มีเลขลำดับและหัวตาราง QUANTITY/UNIT PRICE/AMOUNT (ช้ากว่า 2-3 เท่า), `adaptive` ให้ระบบเลือกวิธีเองทีละหน้า เหมาะกับการขอแค่ยอดรวมหรือเลขที่ |

ตัวอย่าง

```bash
curl -X POST "$BASE_URL/api/v2/extract" \
  -H "X-API-Key: $API_KEY" \
  -F "file=@invoice.pdf" \
  -F "prompt=อ่านเลขที่ใบกำกับ วันที่ และยอดรวมทั้งสิ้น"
```

Response `202 Accepted`

```json
{
  "job_id": "e9d4f62294cc4bb096e395ddbefa2ef3",
  "status_url": "/api/v2/extract/e9d4f62294cc4bb096e395ddbefa2ef3"
}
```

> **เก็บ `job_id` ไว้ทันที** ถ้า network หลุดหลังส่งงาน อย่าส่งไฟล์ซ้ำโดยอัตโนมัติ เพราะจะได้งานซ้ำ

### 3.2 ดูสถานะและผล

`GET /api/v2/extract/{job_id}`

```bash
curl "$BASE_URL/api/v2/extract/e9d4f62294cc4bb096e395ddbefa2ef3" \
  -H "X-API-Key: $API_KEY"
```

Response `200`

```json
{"job_id": "e9d4...", "status": "queued"}
```

```json
{"job_id": "e9d4...", "status": "completed", "result": { ... }}
```

```json
{"job_id": "e9d4...", "status": "failed", "error": {"status_code": 502, "detail": "..."}}
```

- แนะนำให้ดึงผลทุก 3–10 วินาที
- ผลจะเก็บไว้ **24 ชั่วโมง** หลังงานจบ จากนั้นจะได้ `404`

ช่องเสริม (เพิ่มเข้ามา ไม่กระทบโปรแกรมเดิม)

| ช่อง | เมื่อไหร่ | ความหมาย |
|---|---|---|
| `stage` | ระหว่าง `running` | ขั้นที่กำลังทำ: `preprocessing`, `ocr_processing`, `layout_processing`, `validation`, `vlm_fallback` |
| `review_required` | `completed` ของงานที่อ่านแบบ OCR-first (เช่น bank statement) | `true` = มีบางช่องที่ระบบยืนยันไม่ได้ ดูรายการได้จาก `review` เมื่อส่ง `include_evidence=true` |

เมื่อส่ง `include_evidence=true` แต่ละรายการใน `corrections[].changes[]` มี `field`, `from`, `to`, `reason` เหมือนเดิม
และเพิ่ม `original_value`, `corrected_value`, `source` (`rule` = กฎตรวจสอบ, `ocr+rule` = OCR ยืนยัน,
`vlm_candidate+rule` = อ่านภาพส่วนที่สงสัยซ้ำแล้วกฎยืนยัน) รายละเอียดใน [ocr-first-pipeline.md](ocr-first-pipeline.md)

### 3.3 ยกเลิกงาน

`POST /api/v2/extract/{job_id}/cancel`

```bash
curl -X POST "$BASE_URL/api/v2/extract/e9d4f62294cc4bb096e395ddbefa2ef3/cancel" \
  -H "X-API-Key: $API_KEY"
```

| สถานะงานตอนยกเลิก | Response |
|---|---|
| `queued` | `200` `{"status":"cancelled"}` ยกเลิกทันที |
| `running` | `200` `{"status":"cancelling"}` ระบบจะทิ้งผลเมื่อ AI ทำรอบปัจจุบันจบ จากนั้นสถานะเป็น `cancelled` |
| `cancelling` / `cancelled` | `200` สถานะเดิม (เรียกซ้ำได้) |
| `completed` / `failed` | `409` `{"detail":{"error":"job_already_finished","status":"completed"}}` |

---

## 4. การเขียน prompt

### 4.1 Prompt ธรรมดา

บอกสิ่งที่ต้องการเป็นภาษาไทยหรืออังกฤษได้เลย

```
อ่านเลขที่ใบกำกับ วันที่ ชื่อผู้ขาย เลขประจำตัวผู้เสียภาษีผู้ขาย และยอดรวมทั้งสิ้น
```

ผลจะออกมาเป็นรายการ field (ดู [5.1](#51-แบบ-a-prompt-ธรรมดา))

เคล็ดลับ
- ระบุชื่อข้อมูลให้ชัด ระบบจะใช้ชื่อนั้นเป็น `name` ของ field
- ถ้าต้องการยอดเงินเป็นตัวเลข ให้เขียนว่า "ตอบยอดเงินเป็นตัวเลข"
- ถ้าต้องการรายการสินค้า ให้เขียนว่า "อ่านทุกแถวในตารางรายการ"

### 4.2 Prompt ที่ระบุโครงสร้าง JSON (แนะนำสำหรับเชื่อมกับระบบ)

ลงท้าย prompt ด้วย `โครงสร้าง JSON ที่ต้องการ:` หรือ `Requested JSON structure:` ตามด้วยโครงสร้าง

```
อ่านใบกำกับภาษี โครงสร้าง JSON ที่ต้องการ: {"invoice_no":string|null,"date":string|null,"items":[{"no":number|null,"description":string|null,"quantity":number|null,"unit_price":number|null,"amount":number|null}],"grand_total":number|null}
```

กฎการเขียนโครงสร้าง
- ชนิดข้อมูลที่ใช้ได้: `string`, `number`, `boolean` และควรต่อท้ายด้วย `|null` เสมอ เพื่อให้ระบบตอบ `null` เมื่ออ่านไม่ได้
- array ของ object เขียนเป็น `[{ ... }]`
- ชื่อ key ต้องอยู่ในเครื่องหมาย `"..."`
- **ห้ามมีช่องว่างหรือการขึ้นบรรทัดแทรกกลางคำ** เช่น `nu ll` แทน `null` จะได้ error `invalid_requested_structure` (มักเกิดตอน copy-paste)

---

## 5. รูปแบบผลลัพธ์

ผลอยู่ใน field `result` ของ response ตอนสถานะเป็น `completed`

### 5.1 แบบ A: prompt ธรรมดา

```json
{
  "mode": "custom",
  "documents": [
    {
      "page": 1,
      "fields": [
        {"name": "เลขที่ใบกำกับ", "value": "IV-2024-0815", "evidence": "TAX INVOICE No: IV-2024-0815"},
        {"name": "วันที่",        "value": "15/08/2024",   "evidence": "Date: 15/08/2024"},
        {"name": "ยอดรวมทั้งสิ้น", "value": "3,584.50",     "evidence": "GRAND TOTAL 3,584.50"}
      ],
      "warnings": [],
      "review_required": true
    }
  ],
  "page_count": 1,
  "processing_time": {"total_seconds": 5.44, "minutes": 0, "seconds": 5.44}
}
```

| Field | ความหมาย |
|---|---|
| `documents[]` | ผลแยกตามหน้า หนึ่ง element ต่อหนึ่งหน้า |
| `fields[].value` | ค่าที่อ่านได้ เป็น string, number, boolean หรือ `null` |
| `fields[].evidence` | ข้อความบนเอกสารที่ใช้ยืนยันค่า |
| `warnings` | คำเตือน เช่น `ชื่อfield:unconfirmed` แปลว่าหาหลักฐานยืนยันไม่ได้ ระบบจึงตั้ง value เป็น `null` |
| `review_required` | เป็น `true` เสมอ ผลจาก AI ควรให้คนตรวจก่อนนำไปใช้ |

### 5.2 แบบ B: ระบุโครงสร้าง JSON

**`include_evidence=false`** จะได้ JSON ตามโครงสร้างที่ขอ

```json
{
  "invoice_no": "IV-2024-0815",
  "date": "15/08/2024",
  "grand_total": 3584.5,
  "items": [
    {"no": 1, "description": "A4 Paper 80gsm",     "quantity": 10, "unit_price": 120.0, "amount": 1200.0},
    {"no": 2, "description": "Blue Ink Cartridge", "quantity": 2,  "unit_price": 850.0, "amount": 1700.0},
    {"no": 3, "description": "Stapler Heavy Duty", "quantity": 1,  "unit_price": 450.0, "amount": 450.0}
  ]
}
```

ถ้า PDF มีหลายหน้า ผลจะเป็น array หนึ่ง object ต่อหนึ่งหน้า

**`include_evidence=true`** ผลจะถูกห่อพร้อมข้อมูลตรวจสอบ

```json
{
  "result": { "...JSON ตามโครงสร้างที่ขอ...": "" },
  "description_audit": [
    {"page": 1, "localized": true, "rows": [
      {"no": 1, "full": "...", "second_page_read": "...", "description": "A4 Paper 80gsm", "status": "corroborated"}
    ]}
  ],
  "page_routes": []
}
```

| Field | ความหมาย |
|---|---|
| `result` | ข้อมูลตามโครงสร้างที่ขอ |
| `description_audit` | ที่มาของคำอธิบายแต่ละแถวในตารางรายการ `status` เป็น `corroborated` (อ่านซ้ำแล้วตรงกัน) หรือ `needs_review` (ควรให้คนตรวจ) ถ้าเอกสารชัดและอ่านได้ในรอบเดียว ส่วนนี้อาจเป็น `[]` |
| `page_routes` | วิธีที่ระบบใช้กับแต่ละหน้า มีเฉพาะเมื่อ `speed=adaptive` |

---

### 5.3 แบบ C: mode=text (ข้อความทั้งเอกสาร สำหรับ RAG)

ใช้เมื่อต้องการข้อความทั้งเอกสารไปทำ embedding / ค้นหา เช่นเก็บใน Qdrant ไม่ต้องส่ง prompt

```bash
JOB_ID=$(curl -s -X POST "$BASE_URL/api/v2/extract" \
  -H "X-API-Key: $API_KEY" \
  -F "file=@document.pdf" \
  -F "mode=text" \
  -F "chunk_size=1000" -F "chunk_overlap=150" | jq -r .job_id)
# ดึงผลเหมือนโหมดปกติ: GET /api/v2/extract/$JOB_ID
```

ผลลัพธ์ (`result`):

```json
{
  "mode": "text",
  "engine": "ocr",
  "pages": [
    {"page": 1, "source": "paddleocr", "confidence": 0.94,
     "text": "บริษัท ดีเอส ไทย พาณิชย์ จำกัด    17\n424 ถนน ลาดหญ้า ..."}
  ],
  "text": "ข้อความทุกหน้าต่อกัน คั่นหน้าด้วยบรรทัดว่าง",
  "chunks": [
    {"index": 0, "id": "3f0c9a1d2b7e4c11", "page": 1, "start": 0, "end": 721,
     "text": "บริษัท ดีเอส ไทย พาณิชย์ จำกัด    17\n..."}
  ],
  "rotated_pages": null,
  "chars": 721,
  "seconds": 0.5
}
```

| Field | ความหมาย |
|---|---|
| `pages[].source` | `text_layer` = ข้อความในไฟล์ PDF, `paddleocr` = OCR, `vlm` = AI ถอดจากภาพ |
| `pages[].confidence` | ความมั่นใจเฉลี่ยของ OCR (0–1), `null` เมื่อมาจาก text layer หรือ vlm |
| `pages[].warnings` | มีเมื่อมีปัญหา เช่น `no_text_detected`, `vlm_failed_used_ocr` (AI อ่านไม่จบ ใช้ OCR แทน) |
| `chunks[]` | แบ่งตามบรรทัด ไม่ข้ามหน้า แต่ละ chunk มี `page` ไว้อ้างอิงที่มา `start`/`end` คือตำแหน่งใน `pages[].text` ของหน้านั้น |
| `chunks[].id` | id คงที่จากเนื้อหา (ส่งไฟล์เดิมซ้ำได้ id เดิม) ใช้คู่กับ job_id/ชื่อไฟล์เป็น point id ใน Qdrant ได้ |
| `rotated_pages` | หน้าที่สแกนตะแคงและระบบหมุนให้ตรงก่อนอ่าน |

ตัวอย่างเก็บลง Qdrant (Python):

```python
import uuid
res = poll(job_id)["result"]           # จากตัวอย่าง 6.2
points = [{
    "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{file_name}#{c['id']}")),
    "vector": embed(c["text"]),          # โมเดล embedding ของคุณ
    "payload": {"text": c["text"], "page": c["page"], "file": file_name, "job_id": job_id},
} for c in res["chunks"]]
qdrant.upsert(collection_name="documents", points=points)
```

เลือก `text_engine`:

| | `ocr` (ค่าเริ่มต้น) | `vlm` |
|---|---|---|
| ความเร็ว | ~1 วินาที/หน้า | ~15–40 วินาที/หน้า |
| ลำดับข้อความ | ตามตำแหน่งบนหน้า ป้ายกับค่าอยู่บรรทัดเดียวกัน | ตามที่ AI เรียง ตารางเป็น Markdown |
| ข้อควรระวัง | ตัวอักษรไทยเพี้ยนบ้างในสแกนไม่ชัด | อาจเขียนคำที่ไม่ได้พิมพ์ไว้ (เช่นชื่อเขต/ตัวเลขเป็นคำอ่าน) หน้าที่ข้อความแน่นมากอาจอ่านไม่จบ แล้วใช้ OCR แทน |

แนะนำ `ocr` สำหรับเอกสารจำนวนมาก และ PDF ที่สร้างจากโปรแกรม (มี text layer จะได้ข้อความตรงทุกตัว)

#### mode=raw_text (ไม่ใช้ Qdrant)

ส่ง `mode=raw_text` แทน `mode=text` ได้ผลเหมือนกันแต่ไม่มี `chunks` ใช้เมื่อต้องการแค่ข้อความ (เช่น เก็บลงฐานข้อมูล ค้นด้วยคำ หรือส่งต่อให้ระบบอื่น)

```json
{"mode": "raw_text", "engine": "ocr",
 "pages": [{"page": 1, "source": "ocr", "text": "บริษัท ... จำกัด\n...", "confidence": 0.95, "spelling_fixes": 2}],
 "text": "ข้อความทั้งเอกสาร หน้าคั่นด้วยบรรทัดว่าง", "rotated_pages": null, "chars": 1314, "seconds": 3.1}
```

`spelling_fixes` = จำนวนคำที่ระบบแก้ด้วยพจนานุกรมไทยในหน้านั้น (ไม่มี field นี้ = ไม่ได้แก้) ใช้กับ `mode=text` ด้วย ปิดได้ด้วย `thai_fix=false`

## 6. ตัวอย่างโค้ด

### 6.1 Bash (curl + jq)

```bash
BASE_URL="http://qutlbatsxg1xrxdmvhads3dc.161.82.236.14.sslip.io"
API_KEY="<your-api-key>"

JOB_ID=$(curl -s -X POST "$BASE_URL/api/v2/extract" \
  -H "X-API-Key: $API_KEY" \
  -F "file=@invoice.pdf" \
  -F "prompt=อ่านเลขที่ใบกำกับ วันที่ และยอดรวมทั้งสิ้น" | jq -r .job_id)

while true; do
  RES=$(curl -s "$BASE_URL/api/v2/extract/$JOB_ID" -H "X-API-Key: $API_KEY")
  STATUS=$(echo "$RES" | jq -r .status)
  echo "status: $STATUS"
  case "$STATUS" in completed|failed|cancelled) echo "$RES" | jq; break;; esac
  sleep 5
done
```

### 6.2 Python

```python
import os, time, requests

BASE_URL = os.environ["EXTRACT_API_BASE_URL"]
HEADERS = {"X-API-Key": os.environ["EXTRACT_API_KEY"]}
FINAL = {"completed", "failed", "cancelled"}


def submit(path, prompt, include_evidence=False, speed="thorough"):
    with open(path, "rb") as f:
        r = requests.post(f"{BASE_URL}/api/v2/extract", headers=HEADERS,
                          files={"file": f},
                          data={"prompt": prompt,
                                "include_evidence": str(include_evidence).lower(),
                                "speed": speed},
                          timeout=120)
    if r.status_code == 429:
        raise RuntimeError(f"queue full, retry after {r.headers.get('Retry-After')}s")
    r.raise_for_status()
    return r.json()["job_id"]


def wait(job_id, interval=3, max_interval=10):
    while True:
        r = requests.get(f"{BASE_URL}/api/v2/extract/{job_id}", headers=HEADERS, timeout=30)
        r.raise_for_status()
        job = r.json()
        if job["status"] in FINAL:
            return job
        time.sleep(interval)
        interval = min(interval * 1.5, max_interval)


def cancel(job_id):
    r = requests.post(f"{BASE_URL}/api/v2/extract/{job_id}/cancel", headers=HEADERS, timeout=30)
    return r.status_code, r.json()


if __name__ == "__main__":
    job_id = submit("invoice.pdf", "อ่านเลขที่ใบกำกับ วันที่ และยอดรวมทั้งสิ้น")
    job = wait(job_id)
    print(job["status"], job.get("result") or job.get("error"))
```

### 6.3 Node.js (v18 ขึ้นไป, server-side)

```js
import { readFile } from "node:fs/promises";

const BASE_URL = process.env.EXTRACT_API_BASE_URL;
const HEADERS = { "X-API-Key": process.env.EXTRACT_API_KEY };
const FINAL = new Set(["completed", "failed", "cancelled"]);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export async function submit(path, prompt, { includeEvidence = false, speed = "thorough" } = {}) {
  const form = new FormData();
  form.append("file", new Blob([await readFile(path)]), path.split("/").pop());
  form.append("prompt", prompt);
  form.append("include_evidence", String(includeEvidence));
  form.append("speed", speed);
  const res = await fetch(`${BASE_URL}/api/v2/extract`, { method: "POST", headers: HEADERS, body: form });
  if (!res.ok) throw new Error(`${res.status} ${JSON.stringify(await res.json())}`);
  return (await res.json()).job_id;
}

export async function wait(jobId) {
  let interval = 3000;
  for (;;) {
    const res = await fetch(`${BASE_URL}/api/v2/extract/${jobId}`, { headers: HEADERS });
    if (!res.ok) throw new Error(`${res.status} ${JSON.stringify(await res.json())}`);
    const job = await res.json();
    if (FINAL.has(job.status)) return job;
    await sleep(interval);
    interval = Math.min(interval * 1.5, 10000);
  }
}

export async function cancel(jobId) {
  const res = await fetch(`${BASE_URL}/api/v2/extract/${jobId}/cancel`, { method: "POST", headers: HEADERS });
  return { status: res.status, body: await res.json() };
}
```

> **ใช้จาก browser:** API ไม่เปิด CORS และ key ห้ามอยู่ฝั่ง client ให้สร้าง endpoint ใน backend ของคุณเองเพื่อส่งต่อ request (proxy) แล้วแนบ `X-API-Key` ที่ฝั่ง server

---

## 7. Error codes

| HTTP | `detail` | สาเหตุ | วิธีแก้ |
|---|---|---|---|
| 401 | `invalid_api_key` | ไม่ได้แนบ `X-API-Key` หรือ key ผิด | ตรวจ header และ key |
| 404 | `job_not_found` | ไม่มีงานนี้, งานหมดอายุ (เกิน 24 ชม.) หรือเป็นงานของ key อื่น | ตรวจ job_id และ key ที่ใช้ |
| 409 | `job_already_finished` | ยกเลิกงานที่เสร็จหรือล้มเหลวไปแล้ว | ไม่ต้องทำอะไร |
| 413 | `upload_too_large` | ไฟล์ใหญ่เกิน 100 MB | ลดขนาดไฟล์หรือแบ่งไฟล์ |
| 422 | `invalid_document` | ไฟล์ไม่ใช่ PDF/PNG/JPEG, ไฟล์เสีย, PDF ติดรหัสผ่าน หรือรูปใหญ่เกิน 14 ล้านพิกเซล | ตรวจไฟล์ |
| 422 | `invalid_requested_structure` | โครงสร้าง JSON ใน prompt เขียนผิด | ดู [4.2](#42-prompt-ที่ระบุโครงสร้าง-json-แนะนำสำหรับเชื่อมกับระบบ) |
| 422 | `prompt_required` | `mode=json` (ค่าเริ่มต้น) แต่ไม่ได้ส่ง prompt | ส่ง prompt หรือใช้ `mode=text` |
| 422 | (array ของ error) | ไม่ได้ส่ง `file`, prompt ยาวเกิน 12000 ตัวอักษร หรือ `speed`/`mode`/`text_engine`/`chunk_size` ไม่ถูกต้อง | ตรวจข้อมูลในฟอร์ม |
| 429 | `v2_queue_full` | คิวเต็ม (100 งาน) | รอตามค่า header `Retry-After` (วินาที) แล้วส่งใหม่ |
| 503 | `v2_queue_unavailable` | ระบบคิวไม่พร้อม | ลองใหม่ภายหลัง หรือแจ้งผู้ดูแล |
| 503 | `api_keys_not_configured` | ฝั่ง server ยังไม่ได้ตั้ง API key | แจ้งผู้ดูแล |

ถ้างานจบด้วยสถานะ `failed` ดูสาเหตุได้ที่ `error.detail` เช่น

| `error.detail` | ความหมาย |
|---|---|
| `invalid_document` | อ่านไฟล์ไม่ได้ |
| `{"error":"too_many_pages","pages":N,"max_pages":500}` | PDF เกิน 500 หน้า ให้แบ่งไฟล์ |
| `{"error":"all_pages_failed", ...}` | AI อ่านไม่สำเร็จทุกหน้า ลองใช้ไฟล์ที่คมชัดกว่าเดิม |
| `v2_invalid_model_schema` | AI ตอบผิดรูปแบบ ลองส่งใหม่ |
| `internal_error` | ระบบผิดพลาด แจ้งผู้ดูแลพร้อม job_id |

---

## 8. ข้อจำกัดของระบบ

| รายการ | ค่า |
|---|---|
| ขนาดไฟล์สูงสุด | 100 MB |
| จำนวนหน้า PDF สูงสุด | 500 หน้า เกิน 20 หน้าระบบแบ่งอ่านทีละ 20 หน้าแล้วรวมผลให้ (เลขหน้าในผลเป็นเลขหน้าจริงของไฟล์) ใช้เวลาตามจำนวนหน้า เช่น JSON ~20 วินาที/หน้า, `mode=text` ~2 วินาที/หน้า |
| ความยาว prompt | 1–12000 ตัวอักษร |
| งานในคิวสูงสุด (รวมทุกผู้ใช้) | 100 งาน |
| การประมวลผล | ทีละ 1 งาน (ผู้ดูแลปรับได้) สลับคิวระหว่าง API key เพื่อไม่ให้ key เดียวที่ส่งเยอะทำให้คนอื่นรอ ภายใน key เดียวกันเรียงตามลำดับที่ส่ง |
| เวลาประมวลผลโดยประมาณ | 4–10 วินาทีต่อหน้า (ไม่รวมเวลารอคิว) |
| ระยะเวลาเก็บผล | 24 ชั่วโมงหลังงานจบ |
| ไฟล์ต้นฉบับ | ลบทันทีเมื่องานจบหรือถูกยกเลิก |

---

## 9. คำถามที่พบบ่อย

**ส่งหลายไฟล์พร้อมกันได้ไหม**
ได้ ทุกไฟล์จะเข้าคิวและได้ job_id ของตัวเอง ระบบสลับคิวระหว่าง API key ถ้า key หนึ่งส่ง 20 ใบแล้วอีก key ส่ง 1 ใบ ใบของ key ที่สองจะได้ทำเป็นงานถัดไป ไม่ต้องรอ 20 ใบแรก ภายใน key เดียวกันไฟล์ที่ส่งทีหลังจะเสร็จทีหลัง

**ทำอย่างไรให้เร็วที่สุด**
ใช้ `speed=fast` และขอเฉพาะ field ที่ใช้จริง ถ้าไม่ต้องการรายการสินค้า ให้ตัด `items` ออกจากโครงสร้าง (ใบละประมาณ 4 วินาที) ถ้าต้องการรายการสินค้า ใบละประมาณ 7-20 วินาทีตามจำนวนแถว

**`processing_time` ไม่ตรงกับเวลาที่รอจริง**
`processing_time` นับเฉพาะเวลาที่ AI ประมวลผล ไม่รวมเวลารอคิว

**ทำไม value บางตัวเป็น `null`**
ระบบไม่เดาค่า ถ้าอ่านไม่ชัดหรือหาหลักฐานบนเอกสารไม่ได้ จะตอบ `null` และใส่คำเตือนไว้ใน `warnings`

**ยกเลิกงานที่กำลังรันแล้ว ทำไมงานถัดไปยังไม่เริ่มทันที**
ระบบหยุด AI กลางทางไม่ได้ จึงต้องรอให้รอบที่กำลังทำอยู่จบก่อน แล้วค่อยทิ้งผลและเริ่มงานถัดไป

**ข้อมูลเอกสารปลอดภัยไหม**
ไฟล์ต้นฉบับถูกลบทันทีเมื่องานจบ ผลลัพธ์ถูกลบภายใน 24 ชั่วโมง และดูผลได้เฉพาะ key ที่ส่งงาน แต่ server ทดสอบตอนนี้ยังใช้ HTTP ที่ไม่เข้ารหัส ไม่ควรส่งเอกสารที่เป็นความลับสูงจนกว่าจะเปิดใช้ HTTPS
