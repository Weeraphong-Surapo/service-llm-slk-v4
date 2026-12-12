"""Per-job pipeline metrics and processing stage, carried in a thread-local set by the queue worker.

Counts and durations only: no document text, values or results are stored here.
"""
import threading
import time

STAGES = ('queued', 'preprocessing', 'ocr_processing', 'layout_processing', 'validation', 'vlm_fallback',
          'completed', 'review_required', 'failed')
_local = threading.local()


class JobMetrics:
    def __init__(self, on_stage=None):
        self.on_stage = on_stage
        self.started = time.monotonic()
        self.pipeline = None
        self.ocr_engine = None
        self.seconds = {'ocr': 0.0, 'layout': 0.0, 'mapping': 0.0, 'validation': 0.0, 'vlm': 0.0}
        self.pages = 0
        self.ocr_blocks = 0
        self.vlm_calls = 0
        self.page_fallbacks = 0
        self.corrections = 0
        self.review_fields = 0
        self.cancelled = lambda: False
        self.client = None  # API-key digest of the job owner (per-client data such as the customer registry)

    def stage(self, name):
        if self.on_stage:
            try:
                self.on_stage(name)
            except Exception:
                pass

    def add(self, key, seconds):
        self.seconds[key] = self.seconds.get(key, 0.0) + seconds

    def as_dict(self):
        return {'pipeline': self.pipeline, 'ocr_engine': self.ocr_engine, 'pages': self.pages,
                'ocr_blocks': self.ocr_blocks, 'vlm_calls': self.vlm_calls, 'page_fallbacks': self.page_fallbacks,
                'corrections': self.corrections, 'review_fields': self.review_fields,
                **{f'{k}_seconds': round(v, 3) for k, v in self.seconds.items()},
                'total_seconds': round(time.monotonic() - self.started, 3)}


def begin(on_stage=None):
    _local.m = JobMetrics(on_stage)
    return _local.m


def current():
    m = getattr(_local, 'm', None)
    if m is None:
        m = _local.m = JobMetrics()
    return m


def end():
    m = getattr(_local, 'm', None)
    _local.m = None
    return m


class timed:
    """with timed('ocr'): ... adds the elapsed seconds to the current job."""

    def __init__(self, key):
        self.key = key

    def __enter__(self):
        self.t = time.monotonic()
        return self

    def __exit__(self, *exc):
        current().add(self.key, time.monotonic() - self.t)
        return False
