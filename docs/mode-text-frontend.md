# mode=text: ดึงข้อความทั้งเอกสารสำหรับ RAG / Qdrant (คู่มือสำหรับทีม frontend/backend)

ใช้ endpoint เดิมของ Extract API เพิ่มแค่ `mode=text` ไม่ต้องส่ง prompt
ระบบคืนข้อความทีละหน้า และแบ่งเป็น chunk พร้อมเลขหน้า เอาไปทำ embedding แล้วเก็บใน Qdrant ได้ทันที

## 1. ภาพรวม

```
Browser ──(อัปโหลดไฟล์)──► Backend ของเรา ──POST /api/v2/extract (mode=text)──► OCR API ──► 202 {job_id}
                              │
                              └─ ดึงผลทุก 2–5 วินาที: GET /api/v2/extract/{job_id}
                                   queued → running → completed (มี result.chunks)
                              │
                              └─ embed(chunk.text) ──► Qdrant upsert
```

- **ต้องเรียกจาก backend เท่านั้น** เพราะ API key ห้ามอยู่ใน browser และ API ไม่เปิด CORS
- Base URL: `http://qutlbatsxg1xrxdmvhads3dc.161.82.236.14.sslip.io`
- Header: `X-API-Key: <api key>`

## 2. ส่งงาน

`POST /api/v2/extract` (Content-Type: `multipart/form-data`)

| Field | บังคับ | ค่าเริ่มต้น | คำอธิบาย |
|---|---|---|---|
| `file` | ✓ | | PDF, PNG หรือ JPEG ขนาดไม่เกิน 100 MB, PDF ไม่เกิน 500 หน้า (~2 วินาที/หน้า กับ `ocr`) |
| `mode` | ✓ | `json` | ส่ง `text` (มี chunk สำหรับ Qdrant) หรือ `raw_text` (ข้อความอย่างเดียว ไม่มี chunk) |
| `text_engine` | | `ocr` | `ocr` = ใช้ข้อความในไฟล์ PDF ถ้ามี ไม่งั้นใช้ OCR (~1–2 วินาที/หน้า) · `vlm` = AI ถอดข้อความจากภาพ ภาษาไทยสะอาดกว่าแต่ช้า (~8–40 วินาที/หน้า) |
| `chunk_size` | | `1000` | ตัวอักษรสูงสุดต่อ chunk (0–8000), `0` = ไม่แบ่ง chunk |
| `chunk_overlap` | | `150` | ส่วนที่ซ้อนกันระหว่าง chunk (0–2000) นับเป็นบรรทัดเต็ม ระบบจำกัดไม่เกินครึ่งของ `chunk_size` |
| `thai_fix` | | `true` | แก้คำไทยที่ OCR อ่านเพี้ยนด้วยพจนานุกรมไทยและฐานข้อมูลที่อยู่ `false` = ข้อความตามที่ OCR อ่าน |

```bash
curl -X POST "$BASE_URL/api/v2/extract" \
  -H "X-API-Key: $API_KEY" \
  -F "file=@document.pdf" \
  -F "mode=text"
```

Response `202`

```json
{"job_id": "e9d4f62294cc4bb096e395ddbefa2ef3", "status": "queued", "status_url": "/api/v2/extract/e9d4f62294cc4bb096e395ddbefa2ef3"}
```

> เก็บ `job_id` ทันที ถ้า network หลุดหลังส่ง อย่าส่งไฟล์ซ้ำอัตโนมัติ เพราะจะได้งานซ้ำ

## 3. ดึงผล

`GET /api/v2/extract/{job_id}` ดึงทุก 2–5 วินาที จนกว่า `status` จะเป็น `completed`, `failed` หรือ `cancelled`

| status | ความหมาย |
|---|---|
| `queued` | รอคิว |
| `running` | กำลังอ่าน (มี `stage` บอกขั้นตอน) |
| `completed` | เสร็จ ผลอยู่ใน `result` |
| `failed` | ไม่สำเร็จ รายละเอียดอยู่ใน `error` |
| `cancelled` | ถูกยกเลิก |

ผลเก็บไว้ 24 ชั่วโมงหลังงานจบ จากนั้นจะได้ `404 job_not_found`

## 4. รูปแบบผล (`status = completed`)

```json
{
  "job_id": "e9d4f62294cc4bb096e395ddbefa2ef3",
  "status": "completed",
  "result": {
    "mode": "text",
    "engine": "ocr",
    "pages": [
      {"page": 1, "source": "paddleocr", "confidence": 0.94,
       "text": "บริษัท ดีเอส ไทย พาณิชย์ จำกัด    17\n424 ถนน ลาดหญ้า แขวงคลองสาน ..."},
      {"page": 2, "source": "text_layer", "confidence": null, "text": "..."}
    ],
    "text": "ข้อความทุกหน้าต่อกัน คั่นแต่ละหน้าด้วยบรรทัดว่าง",
    "chunks": [
      {"index": 0, "id": "3f0c9a1d2b7e4c11", "page": 1, "start": 0, "end": 980,
       "text": "บริษัท ดีเอส ไทย พาณิชย์ จำกัด    17\n..."},
      {"index": 1, "id": "a81b0e5c77d24f90", "page": 1, "start": 830, "end": 1589, "text": "..."}
    ],
    "rotated_pages": [{"page": 1, "degrees": 270}],
    "chars": 1589,
    "seconds": 2.11
  }
}
```

| Field | ความหมาย |
|---|---|
| `pages[].page` | เลขหน้า เริ่มที่ 1 |
| `pages[].source` | ที่มาของข้อความ: `text_layer` (ข้อความในไฟล์ PDF ตรงทุกตัว), `paddleocr` (OCR), `vlm` (AI ถอดจากภาพ) |
| `pages[].confidence` | ความมั่นใจเฉลี่ยของ OCR (0–1) เป็น `null` เมื่อมาจาก text_layer หรือ vlm ถ้าต่ำกว่า ~0.8 แปลว่าสแกนไม่ชัด |
| `pages[].warnings` | มีเฉพาะเมื่อมีปัญหา: `no_text_detected` (หน้าว่าง/อ่านไม่ได้), `vlm_failed_used_ocr` (AI อ่านไม่จบ ระบบใช้ OCR แทน) |
| `text` | ข้อความทั้งเอกสาร |
| `chunks[].id` | id ที่สร้างจากเนื้อหา ไฟล์เดิมได้ id เดิม |
| `chunks[].page` | หน้าที่ chunk นี้อยู่ chunk ไม่ข้ามหน้า |
| `chunks[].start` / `end` | ตำแหน่งตัวอักษรใน `pages[].text` ของหน้านั้น (ใช้ไฮไลต์ที่มา) |
| `chunks[].text` | ข้อความที่จะเอาไป embed |
| `rotated_pages` | หน้าที่สแกนตะแคงและระบบหมุนให้ตรงก่อนอ่าน, `null` ถ้าไม่มี |

ลักษณะข้อความ
- เรียงตามตำแหน่งบนหน้า บนลงล่าง ซ้ายไปขวา ข้อความที่อยู่แถวเดียวกันอยู่บรรทัดเดียวกัน ช่องว่างกว้างแสดงเป็น 4 space เช่น `รวมเงิน    1,000.00`
- chunk ตัดที่ท้ายบรรทัด และ chunk ถัดไปเริ่มซ้อนย้อนกลับไม่เกิน `chunk_overlap` ตัวอักษร
- `text_engine=vlm` ตารางจะออกเป็น Markdown table

## 5. ตัวอย่างโค้ด backend (Node.js 18+)

```js
const BASE_URL = process.env.OCR_BASE_URL;
const HEADERS = { "X-API-Key": process.env.OCR_API_KEY };

export async function extractText(buffer, fileName, { engine = "ocr", chunkSize = 1000, overlap = 150 } = {}) {
  const form = new FormData();
  form.append("file", new Blob([buffer]), fileName);
  form.append("mode", "text");
  form.append("text_engine", engine);
  form.append("chunk_size", String(chunkSize));
  form.append("chunk_overlap", String(overlap));
  const sub = await fetch(`${BASE_URL}/api/v2/extract`, { method: "POST", headers: HEADERS, body: form });
  if (sub.status !== 202) throw new Error(`submit ${sub.status}: ${await sub.text()}`);
  const { job_id } = await sub.json();

  for (;;) {
    await new Promise((r) => setTimeout(r, 3000));
    const res = await fetch(`${BASE_URL}/api/v2/extract/${job_id}`, { headers: HEADERS });
    const body = await res.json();
    if (body.status === "completed") return { jobId: job_id, ...body.result };
    if (body.status === "failed" || body.status === "cancelled") throw new Error(JSON.stringify(body.error ?? body.status));
  }
}
```

## 6. ตัวอย่างเก็บลง Qdrant (Python)

```python
import uuid
from qdrant_client import QdrantClient
from qdrant_client.models import PointStruct

res = extract_text(file_bytes, file_name)          # ผล result จากข้อ 4
points = [
    PointStruct(
        id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{doc_id}#{c['id']}")),   # doc_id = id เอกสารในระบบเรา
        vector=embed(c["text"]),                                           # โมเดล embedding ของเรา
        payload={"doc_id": doc_id, "file": file_name, "page": c["page"],
                 "chunk": c["index"], "text": c["text"], "job_id": res["job_id"]},
    )
    for c in res["chunks"]
]
QdrantClient(url=QDRANT_URL).upsert(collection_name="documents", points=points)
```

- ใช้ `doc_id + chunk.id` เป็น point id: อัปโหลดไฟล์เดิมซ้ำจะ upsert ทับ ไม่เกิดข้อมูลซ้ำ
- เวลาแก้หรือลบเอกสาร ให้ลบ point ด้วย filter `doc_id` ก่อนเก็บใหม่ เพราะถ้าเนื้อหาเปลี่ยน id ของ chunk ก็เปลี่ยน

## 7. Error ที่ต้องจัดการ

| HTTP | `detail` | สาเหตุ | ทำอย่างไร |
|---|---|---|---|
| 401 | `invalid_api_key` | ไม่ได้ส่ง key หรือ key ผิด | ตรวจ header |
| 404 | `job_not_found` | job_id ผิด, เกิน 24 ชม. หรือเป็นงานของ key อื่น | ตรวจ job_id |
| 413 | `upload_too_large` | ไฟล์เกิน 100 MB | ลดขนาดหรือแบ่งไฟล์ |
| 422 | `invalid_document` | ไม่ใช่ PDF/PNG/JPEG, ไฟล์เสีย, PDF มีรหัสผ่าน หรือรูปเกิน 14 ล้านพิกเซล (อาจมาตอนส่ง หรือเป็น `error.detail` ของงาน `failed`) | แจ้งผู้ใช้ |
| 422 | `{"error":"too_many_pages",...}` | PDF เกิน 500 หน้า (เป็น `error.detail` ของงาน `failed`) | ให้ผู้ใช้แบ่งไฟล์ |
| 422 | (array ของ error) | ค่า `mode` / `text_engine` / `chunk_size` / `chunk_overlap` ผิด | ตรวจค่าในฟอร์ม |
| 429 | `v2_queue_full` | คิวเต็ม (100 งาน) | รอตาม header `Retry-After` แล้วส่งใหม่ |
| 503 | `v2_queue_unavailable` | ระบบคิวไม่พร้อม | ลองใหม่ภายหลัง |

## 8. ข้อแนะนำ

- ใช้ `text_engine=ocr` (ค่าเริ่มต้น) สำหรับงานทั่วไป เพราะเร็วและไม่แต่งคำเพิ่ม PDF ที่สร้างจากโปรแกรม (Word/Excel/ระบบบัญชี) จะได้ข้อความตรงทุกตัว
- `vlm` เหมาะกับสแกนที่ OCR อ่านเพี้ยนมาก (`confidence` ต่ำ) แต่อาจเขียนคำที่ไม่ได้พิมพ์ไว้ และหน้าที่ข้อความแน่นมากอาจอ่านไม่จบ ระบบจะใช้ OCR แทนให้อัตโนมัติ
- ไฟล์เกิน 20 หน้า ระบบแบ่งอ่านทีละ 20 หน้าและรวมผลให้เอง (สูงสุด 500 หน้า)
- เวลาโดยประมาณ: OCR ~1–2 วินาที/หน้า บวกเวลารอคิวถ้ามีงานอื่นอยู่
