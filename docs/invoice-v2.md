> Removed: the `/api/v2/ocr` route is no longer served. Use the queued `/api/v2/extract` (docs/v2-jobs.md). The notes below describe the internal invoice pipeline only.

# Invoice OCR v2: consuming results

POST `/api/v2/ocr` with multipart `file` and optional `owner_tax_id`. A blank owner is allowed: an invoice may remain `unknown` because buy/sell is relative to the ledger owner. Never use that parameter to fill a missing ID on the source.

In addition to `documents[]` and `page_count`, successful responses include `processing_time` with `total_seconds`, `minutes` (whole minutes), and `seconds` (remainder, fractional seconds). This measures elapsed server time inside the OCR handler, including all page reads, model calls, retries and validation; it excludes multipart parsing/upload and sending the response. Use curl `-w '%{time_total}'` for end-to-end time.

Read each page's `warnings` and `review_required`. Null is not zero. A valid checksum does not establish party ownership; a numeric postal code is not a branch code. Do not treat matching invoice totals alone as proof of item quantity, unit price or amount. An HTTP 200 means the packet returned, not that it is ready to post. Run only one worker per GPU queue. The CPU corroboration dictionaries are downloaded by revision and verified during image build; uploaded invoices are never sent to a remote OCR provider.
