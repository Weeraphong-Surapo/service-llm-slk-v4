"""OCR-first page reading: every page becomes an OCRPage of OCRBlocks (text, pixel bbox, confidence, source).

Providers only report text that is on the page; they never fill gaps. Text-layer PDFs use the
embedded words, scans and images use PaddleOCR PP-OCRv5 (GPU by default) and Tesseract is the
fallback when Paddle is disabled or cannot start. Bounding boxes are pixels of OCRPage.image, the
kept original render, so any block can be cropped again at full resolution.
"""
import io
import logging
import math
import os
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from statistics import median

import pymupdf
from PIL import Image, ImageOps

LOG = logging.getLogger(__name__)
MAX_PAGES = 20
MAX_PIXELS = 14_000_000
# Thai fonts often map positioned vowels and tone marks to the Private Use Area or to spacing
# modifier letters (U+02B0-02FF) in the text layer; such a layer reads wrong and is OCR'd instead.
PUA = re.compile('[\ue000-\uf8ff\u02b0-\u02ff]')
SARA_AM = ('\u0e4d\u0e32', '\u0e33')  # nikhahit + sara aa as written by many PDF producers
# Legacy Thai fonts (e.g. accounting-report printers) put digits and tone marks on Latin-Extended-A / Cyrillic
# code points. The Thai letters are right, so these are mapped back instead of trusting nothing.
LEGACY_THAI = {**{chr(0x158 + i): str(i) for i in range(10)},
               '\u00c9': '\u0e48', '\u00ca': '\u0e49', '\u00cd': '\u0e4c',   # mai ek, mai tho, thanthakhat
               '\u0477': '\u0e48', '\u0478': '\u0e49', '\u049f': '\u0e49', '\u047b': '\u0e4c'}
_LEGACY_TABLE = str.maketrans(LEGACY_THAI)
# Anything still outside Thai/ASCII/common punctuation after the repair means the font is scrambled.
_THAI = re.compile('[\u0e01-\u0e5b]')
_STRAY_ONLY = re.compile('[\u00c0-\u024f\u0370-\u04ff]')


def repair_legacy_thai(text, thai_page=None):
    """Map legacy-font digits and tone marks back to Thai/ASCII. Only applied to text that has Thai letters,
    or when the caller knows the whole page does (a word that is only digits has none)."""
    if thai_page is None:
        thai_page = bool(_THAI.search(text))
    return text.translate(_LEGACY_TABLE) if thai_page else text


class OCRUnavailable(RuntimeError):
    pass


@dataclass
class OCRBlock:
    id: str
    text: str
    bbox: tuple  # (x0, y0, x1, y1) in pixels of OCRPage.image
    confidence: float | None
    source: str

    def to_json(self, width, height):
        x0, y0, x1, y1 = self.bbox
        return {'id': self.id, 'text': self.text, 'bbox': [round(v, 1) for v in self.bbox],
                'bbox_norm': [round(x0 / width, 4), round(y0 / height, 4), round(x1 / width, 4), round(y1 / height, 4)],
                'confidence': None if self.confidence is None else round(self.confidence, 4), 'source': self.source}


@dataclass
class OCRPage:
    page: int
    width: int
    height: int
    dpi: int | None
    image: bytes  # original PNG render; crops and VLM reads come from here
    blocks: list = field(default_factory=list)
    source: str = 'none'
    seconds: float = 0.0
    deskew_degrees: float = 0.0
    warnings: list = field(default_factory=list)

    def mean_confidence(self):
        scores = [b.confidence for b in self.blocks if b.confidence is not None]
        return sum(scores) / len(scores) if scores else None

    def to_json(self):
        return {'page': self.page, 'width': self.width, 'height': self.height, 'dpi': self.dpi, 'source': self.source,
                'seconds': round(self.seconds, 3), 'deskew_degrees': self.deskew_degrees, 'warnings': list(self.warnings),
                'blocks': [b.to_json(self.width, self.height) for b in self.blocks]}


def _env_int(name, default, low=1):
    try:
        return max(low, int(os.getenv(name, str(default))))
    except ValueError:
        return default


# Paddle predictors are not thread safe; one gate bounds concurrent GPU OCR calls.
ocr_gate = threading.BoundedSemaphore(_env_int('V2_OCR_CONCURRENCY', 1))


def _png(im):
    out = io.BytesIO(); im.save(out, format='PNG'); return out.getvalue()


# ---- providers ---------------------------------------------------------------------
class PaddleProvider:
    """PaddleOCR PP-OCRv5 (Thai + English recognizer). Loaded once per process, then reused."""
    name = 'paddleocr'

    def __init__(self):
        self._ocr = None
        self._lock = threading.Lock()
        self.error = None
        self.device = os.getenv('V2_OCR_DEVICE', 'gpu:0')
        if self.device == 'cuda':
            self.device = 'gpu:0'
        self.det = os.getenv('V2_OCR_DET_MODEL', 'PP-OCRv5_mobile_det')
        self.rec = os.getenv('V2_OCR_REC_MODEL', 'th_PP-OCRv5_mobile_rec')

    def load(self):
        if self._ocr is not None:
            return self._ocr
        with self._lock:
            if self._ocr is not None:
                return self._ocr
            if self.error:
                raise OCRUnavailable(self.error)
            try:
                os.environ.setdefault('PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK', 'True')
                if self.device == 'cpu':
                    os.environ['FLAGS_enable_pir_api'] = '0'  # PP-OCRv5 on Paddle CPU (see engine.py)
                import paddle
                from paddleocr import PaddleOCR
                if self.device.startswith('gpu') and not (paddle.is_compiled_with_cuda() and paddle.device.cuda.device_count()):
                    raise RuntimeError('no CUDA device visible to PaddlePaddle')
                self._ocr = PaddleOCR(lang='th', ocr_version='PP-OCRv5', device=self.device,
                                      text_detection_model_name=self.det, text_recognition_model_name=self.rec,
                                      text_recognition_batch_size=_env_int('V2_OCR_BATCH_SIZE', 8),
                                      # Detection on a copy capped at this side; recognition crops come
                                      # from the full-resolution page, so small digits keep their detail.
                                      text_det_limit_type='max', text_det_limit_side_len=_env_int('V2_OCR_DET_MAX_SIDE', 1600, low=320),
                                      use_doc_orientation_classify=False, use_doc_unwarping=False,
                                      use_textline_orientation=False, enable_mkldnn=False)
            except Exception as exc:  # keep the reason; callers fall back to Tesseract
                self.error = f'{type(exc).__name__}: {exc}'
                LOG.exception('PaddleOCR initialisation failed')
                raise OCRUnavailable(self.error) from exc
            return self._ocr

    def read(self, im):
        """Return [(text, (x0,y0,x1,y1), confidence, polygon)] for an RGB PIL image."""
        import numpy as np
        ocr = self.load()
        bgr = np.asarray(im.convert('RGB'))[:, :, ::-1].copy()
        try:
            with ocr_gate:
                res = ocr.predict(bgr)[0]
                if self.device.startswith('gpu') and os.getenv('V2_OCR_RELEASE_GPU_CACHE', '1') != '0':
                    # Hand cached blocks back to the driver so Ollama models loaded later find the VRAM free.
                    import paddle
                    paddle.device.cuda.empty_cache()
        except Exception as exc:  # e.g. GPU memory taken by other models: this page falls back to Tesseract
            LOG.warning('PaddleOCR predict failed: %s', type(exc).__name__)
            raise OCRUnavailable(f'predict_failed:{type(exc).__name__}') from exc
        out = []
        polys = list(res.get('rec_polys', []))
        for i, (text, score, box) in enumerate(zip(res['rec_texts'], res['rec_scores'], res['rec_boxes'])):
            text = unicodedata.normalize('NFC', str(text)).strip()
            if text:
                out.append((text, tuple(float(v) for v in box), float(score), polys[i] if i < len(polys) else None))
        return out


class TesseractProvider:
    """CPU fallback through PyMuPDF's Tesseract bridge (tha+eng). No per-word confidence."""
    name = 'tesseract'

    def read(self, im):
        from .v2_local_ocr import words_for
        words, width, height = words_for(_png(im.convert('RGB')))
        sx, sy = im.width / width, im.height / height
        lines = {}
        for x0, y0, x1, y1, w, block, line, _ in words:
            lines.setdefault((block, line), []).append((x0, y0, x1, y1, w))
        out = []
        for ws in lines.values():
            for seg in _split_gaps(sorted(ws), im.width / sx):
                x0 = min(w[0] for w in seg); y0 = min(w[1] for w in seg); x1 = max(w[2] for w in seg); y1 = max(w[3] for w in seg)
                out.append((' '.join(w[4] for w in seg), (x0 * sx, y0 * sy, x1 * sx, y1 * sy), None, None))
        return out


def _split_gaps(words, page_width):
    """Split one line of words where the horizontal gap is a column gap, not a word space."""
    if not words:
        return []
    heights = [w[3] - w[1] for w in words]
    gap = max(2.2 * median(heights), page_width * 0.02)
    segs, cur = [], [words[0]]
    for w in words[1:]:
        if w[0] - cur[-1][2] > gap:
            segs.append(cur); cur = [w]
        else:
            cur.append(w)
    segs.append(cur)
    return segs


_providers = {}


def provider(name=None):
    name = (name or os.getenv('V2_OCR_ENGINE', 'paddleocr')).lower()
    if name not in _providers:
        _providers[name] = PaddleProvider() if name == 'paddleocr' else TesseractProvider()
    return _providers[name]


def warm():
    """Load the OCR model at startup so the first job does not pay for it."""
    p = provider()
    if isinstance(p, PaddleProvider):
        try:
            p.load()
        except OCRUnavailable:
            pass


# ---- text layer ----------------------------------------------------------------------
def text_layer_quality(page):
    """True when a PDF page carries a usable, visible text layer (not a scan with a hidden OCR layer)."""
    words = page.get_text('words')
    text = repair_legacy_thai(''.join(w[4] for w in words))
    if len(text) < 20 or '\ufffd' in text or PUA.search(text):
        return False
    if _THAI.search(text) and _STRAY_ONLY.search(text):  # scrambled font that the repair table does not cover
        return False
    area = page.rect.width * page.rect.height
    for info in page.get_image_info():
        x0, y0, x1, y1 = info['bbox']
        if (x1 - x0) * (y1 - y0) > 0.5 * area:  # a page-sized picture: the visible content is the image
            return False
    try:
        if any(span['type'] == 3 or span.get('opacity', 1) < 0.95 for span in page.get_texttrace()):
            return False  # invisible text (render mode 3) is an OCR overlay, not the document
    except Exception:
        return False
    printable = sum(1 for c in text if c.isprintable())
    return printable / len(text) > 0.98


def _text_layer_blocks(page, scale):
    lines = {}
    thai_page = bool(_THAI.search(page.get_text()))
    for x0, y0, x1, y1, w, block, line, _ in page.get_text('words', sort=True):
        lines.setdefault((block, line), []).append((x0, y0, x1, y1, unicodedata.normalize('NFC', repair_legacy_thai(w, thai_page)).replace(*SARA_AM)))
    out = []
    for ws in lines.values():
        for seg in _split_gaps(sorted(ws), page.rect.width):
            x0 = min(w[0] for w in seg); y0 = min(w[1] for w in seg); x1 = max(w[2] for w in seg); y1 = max(w[3] for w in seg)
            out.append((' '.join(w[4] for w in seg), (x0 * scale, y0 * scale, x1 * scale, y1 * scale), 1.0, None))
    return out


# ---- preprocessing -------------------------------------------------------------------
def _skew_degrees(polys):
    """Median baseline angle of long text lines; 0 when there is no reliable signal."""
    angles = []
    for p in polys:
        if p is None or len(p) < 4:
            continue
        (x0, y0), (x1, y1) = p[0], p[1]
        if x1 - x0 > 120:
            angles.append(math.degrees(math.atan2(y1 - y0, x1 - x0)))
    return median(angles) if len(angles) >= 8 else 0.0


def _ocr_image(im, prov):
    """OCR an RGB image; re-run once on a deskewed copy when text lines are visibly tilted."""
    rows = prov.read(im)
    angle = _skew_degrees([r[3] for r in rows]) if isinstance(prov, PaddleProvider) else 0.0
    min_skew = float(os.getenv('V2_OCR_DESKEW_MIN_DEGREES', '0.6'))
    if abs(angle) >= min_skew and abs(angle) <= 15:
        im = im.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor='white')
        rows = prov.read(im)
        return im, rows, round(angle, 2)
    return im, rows, 0.0


def render_dpi(page, wanted, max_pixels=MAX_PIXELS):
    """Render resolution for a PDF page: `wanted`, lowered so the image stays within max_pixels.

    Scanners often save a scan with one point per pixel, so an A4 scan shows up as a 1900x2780-point (66 cm)
    page: at 250 dpi it would be 64 MP. Lowering the dpi then renders the scan at its own resolution, so no
    detail is lost. Pages that would end up too small to read are refused."""
    w, h = page.rect.width, page.rect.height
    d = float(wanted)
    # A page that is one scanned image gains nothing above the scan's own resolution.
    try:
        full = [i for i in page.get_image_info() if (i['bbox'][2] - i['bbox'][0]) * (i['bbox'][3] - i['bbox'][1]) > 0.9 * w * h]
    except Exception:
        full = []
    if len(full) == 1 and full[0].get('width'):
        native = 72 * full[0]['width'] / max(1.0, full[0]['bbox'][2] - full[0]['bbox'][0])
        d = min(d, max(native, 72 * 1600 / max(w, h)))  # but keep at least 1600 px on the long side
    if w * h * (d / 72) ** 2 > max_pixels:
        d = 72 * math.sqrt(max_pixels / (w * h)) * 0.995  # margin for pixel rounding
    if max(w, h) * d / 72 < 1000:
        raise ValueError('page_pixel_limit')
    return d


def render(page, dpi):
    """PNG bytes of a page at a (possibly fractional) dpi."""
    z = dpi / 72
    return page.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False).tobytes('png')


def page_sources(raw, dpi=None):
    """Yield (page_no, PIL image, text-layer page or None, dpi) without loading every page at once."""
    dpi = dpi or _env_int('V2_OCR_DPI', 300, low=72)
    if raw.startswith(b'%PDF-'):
        with pymupdf.open(stream=raw, filetype='pdf') as doc:
            if doc.needs_pass or not 1 <= len(doc) <= MAX_PAGES:
                raise ValueError('encrypted_or_page_limit')
            for n, p in enumerate(doc, 1):
                d = render_dpi(p, dpi)
                im = Image.open(io.BytesIO(render(p, d))).convert('RGB')
                yield n, im, p if text_layer_quality(p) else None, int(round(d))
    else:
        with Image.open(io.BytesIO(raw)) as src:
            if src.format not in ('PNG', 'JPEG') or src.width * src.height > MAX_PIXELS:
                raise ValueError('unsupported_image')
            res = src.info.get('dpi')
            yield 1, ImageOps.exif_transpose(src).convert('RGB'), None, int(res[0]) if res else None


def read_pages(raw, dpi=None):
    """OCRPage per page. A good text layer is used as is; otherwise the page image is OCR'd."""
    for n, im, text_page, d in page_sources(raw, dpi):
        started = time.monotonic(); warnings = []; angle = 0.0
        if text_page is not None:
            rows = _text_layer_blocks(text_page, d / 72); source = 'text_layer'
        else:
            prov = provider()
            try:
                im, rows, angle = _ocr_image(im, prov); source = prov.name
            except OCRUnavailable as exc:
                warnings.append('ocr_engine_fallback:' + str(exc)[:80])
                im, rows, angle = _ocr_image(im, provider('tesseract')); source = 'tesseract'
        rows.sort(key=lambda r: (round(r[1][1] / 8), r[1][0]))
        blocks = [OCRBlock(f'p{n}b{i}', t, b, c, source) for i, (t, b, c, _) in enumerate(rows, 1)]
        page = OCRPage(n, im.width, im.height, d, _png(im), blocks, source, time.monotonic() - started, angle, warnings)
        if not blocks:
            page.warnings.append('no_text_detected')
        yield page


def crop(page, bbox, pad=0.5, max_side=1800):
    """PNG crop of page.image around a pixel bbox, padded by `pad` x the box height (min 12 px)."""
    x0, y0, x1, y1 = bbox
    m = max(12, (y1 - y0) * pad)
    with Image.open(io.BytesIO(page.image)) as im:
        box = (max(0, int(x0 - m * 3)), max(0, int(y0 - m)), min(im.width, int(x1 + m * 3)), min(im.height, int(y1 + m)))
        region = im.crop(box)
        if max(region.size) > max_side:
            region.thumbnail((max_side, max_side))
        elif max(region.size) < 400:  # small crops are upscaled so the VLM sees each stroke
            f = 400 / max(region.size)
            region = region.resize((int(region.width * f), int(region.height * f)), Image.LANCZOS)
        return _png(region)


def _sideways_turn(im, prov):
    """Degrees (clockwise) that make a sideways page upright, 0 when it already reads across.
    A page scanned at 90 degrees has text boxes taller than wide; the upright turn is the one whose OCR reads
    with clearly higher confidence."""
    rows = prov.read(im)
    if len(rows) < 12:
        return 0
    tall = sum(1 for _, b, _, _ in rows if (b[3] - b[1]) > 1.5 * (b[2] - b[0]))
    if tall < 0.6 * len(rows):
        return 0
    score = {}
    for ccw, cw in ((90, 270), (270, 90)):
        r = prov.read(im.rotate(ccw, expand=True))
        score[cw] = sum(c for _, _, c, _ in r) / len(r) if len(r) >= 12 else 0.0
    best = max(score, key=score.get); other = min(score, key=score.get)
    return best if score[best] >= 0.8 and score[best] - score[other] >= 0.1 else 0


def upright(raw):
    """raw with sideways pages turned upright (V2_AUTO_ROTATE=1), so the VLM and the OCR read them across.
    Returns (raw, [(page_no, degrees)]). Any OCR failure leaves the document as it is."""
    if os.getenv('V2_AUTO_ROTATE', '1') == '0':
        return raw, []
    prov = provider()
    turned = []
    try:
        if raw.startswith(b'%PDF-'):
            with pymupdf.open(stream=raw, filetype='pdf') as doc:
                if doc.needs_pass or not 1 <= len(doc) <= MAX_PAGES:
                    return raw, []
                for n, p in enumerate(doc, 1):
                    d = min(110.0, 72 * 1400 / max(p.rect.width, p.rect.height))
                    im = Image.open(io.BytesIO(render(p, d))).convert('RGB')
                    cw = _sideways_turn(im, prov)
                    if cw:
                        p.set_rotation((p.rotation + cw) % 360); turned.append((n, cw))
                return (doc.tobytes(garbage=0, deflate=True) if turned else raw), turned
        with Image.open(io.BytesIO(raw)) as src:
            if src.format not in ('PNG', 'JPEG') or src.width * src.height > MAX_PIXELS:
                return raw, []
            im = ImageOps.exif_transpose(src).convert('RGB')
        small = im.copy(); small.thumbnail((1400, 1400))
        cw = _sideways_turn(small, prov)
        if not cw:
            return raw, []
        out = io.BytesIO(); im.rotate(-cw, expand=True).save(out, format='PNG')
        return out.getvalue(), [(1, cw)]
    except Exception as exc:  # orientation is a convenience: the job continues with the file as sent
        LOG.warning('v2 auto-rotate skipped: %s', type(exc).__name__)
        return raw, []
