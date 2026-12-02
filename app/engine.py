from __future__ import annotations

import importlib.metadata
import logging
import os
import subprocess
import threading
from collections.abc import Mapping
from typing import Any

import numpy as np
from PIL import Image

from app.config import Settings
from app.schemas import BoundingBox, ModelInformation, PageResult, Point, TextBlock

logger = logging.getLogger(__name__)


class ModelUnavailableError(RuntimeError):
    pass


class PaddleOCRProvider:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._pipeline: Any = None
        self.ready = False
        self.error: str | None = None
        self.paddle_version: str | None = None
        self.paddleocr_version: str | None = None
        self._semaphore = threading.BoundedSemaphore(settings.inference_concurrency)

    def initialize(self) -> None:
        try:
            # PaddleOCR 3.7 + PaddlePaddle CPU can enter an unsupported
            # oneDNN/PIR path for PP-OCRv5. Keep this workaround CPU-only.
            if self.settings.device == "cpu":
                os.environ["FLAGS_enable_pir_api"] = "0"
            import paddle
            from paddleocr import PaddleOCR

            self.paddle_version = paddle.__version__
            self.paddleocr_version = importlib.metadata.version("paddleocr")
            if self.settings.device.startswith("gpu"):
                if not paddle.is_compiled_with_cuda():
                    raise RuntimeError("PaddlePaddle is not compiled with CUDA")
                if paddle.device.cuda.device_count() < 1:
                    raise RuntimeError("No CUDA device is visible to PaddlePaddle")
            self._pipeline = PaddleOCR(
                lang=self.settings.model_language,
                ocr_version="PP-OCRv5",
                device=self.settings.device,
                text_detection_model_name=self.settings.detection_model,
                text_recognition_model_name=self.settings.recognition_model,
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=False,
                enable_mkldnn=self.settings.device != "cpu",
            )
            self.ready = True
            self.error = None
        except Exception as exc:  # model diagnostics must remain visible through health
            self.ready = False
            self.error = f"{type(exc).__name__}: {exc}"
            logger.exception("PaddleOCR initialization failed")

    def model_information(self) -> ModelInformation:
        return ModelInformation(
            detection_model=self.settings.detection_model,
            recognition_model=self.settings.recognition_model,
            device=self.settings.device,
            paddle_version=self.paddle_version,
            paddleocr_version=self.paddleocr_version,
        )

    def recognize(self, image: Image.Image, page_number: int) -> PageResult:
        if not self.ready or self._pipeline is None:
            raise ModelUnavailableError(self.error or "OCR model is not ready")
        with self._semaphore:
            predictions = list(self._pipeline.predict(np.asarray(image)))
        return self._normalize(predictions, page_number)

    def _normalize(self, predictions: list[Any], page_number: int) -> PageResult:
        blocks: list[TextBlock] = []
        for prediction in predictions:
            payload = self._as_mapping(prediction)
            texts = self._as_list(payload.get("rec_texts"))
            scores = self._as_list(payload.get("rec_scores"))
            polygon_value = payload.get("rec_polys")
            if polygon_value is None:
                polygon_value = payload.get("dt_polys")
            polygons = self._as_list(polygon_value)
            for index, raw_text in enumerate(texts):
                text = str(raw_text).strip()
                if not text:
                    continue
                confidence = self._score(scores[index]) if index < len(scores) else None
                polygon = polygons[index] if index < len(polygons) else None
                blocks.append(
                    TextBlock(
                        text=text,
                        confidence=confidence,
                        bounding_box=self._bounding_box(polygon),
                    )
                )

        scores = [block.confidence for block in blocks if block.confidence is not None]
        confidence = sum(scores) / len(scores) if scores else None
        warnings: list[str] = []
        if not blocks:
            warnings.append("no_text_detected")
        if confidence is not None and confidence < self.settings.low_confidence_threshold:
            warnings.append("low_ocr_confidence")
        return PageResult(
            page_number=page_number,
            extracted_text="\n".join(block.text for block in blocks),
            text_blocks=blocks,
            bounding_boxes=[block.bounding_box for block in blocks],
            confidence=confidence,
            warnings=warnings,
        )

    @staticmethod
    def _as_mapping(prediction: Any) -> Mapping[str, Any]:
        if isinstance(prediction, Mapping):
            payload: Any = prediction
        else:
            payload = getattr(prediction, "json", {})
            if callable(payload):
                payload = payload()
        if not isinstance(payload, Mapping):
            return {}
        nested = payload.get("res")
        return nested if isinstance(nested, Mapping) else payload

    @staticmethod
    def _as_list(value: Any) -> list[Any]:
        if value is None:
            return []
        if hasattr(value, "tolist"):
            value = value.tolist()
        return value if isinstance(value, list) else list(value)

    @staticmethod
    def _score(value: Any) -> float | None:
        try:
            return max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _bounding_box(polygon: Any) -> BoundingBox:
        if hasattr(polygon, "tolist"):
            polygon = polygon.tolist()
        points: list[Point] = []
        if isinstance(polygon, (list, tuple)):
            for point in polygon[:4]:
                if isinstance(point, (list, tuple)) and len(point) >= 2:
                    points.append(Point(x=float(point[0]), y=float(point[1])))
        while len(points) < 4:
            points.append(Point(x=0.0, y=0.0))
        return BoundingBox(points=points[:4])


def gpu_diagnostics(configured_device: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "available": False,
        "paddle_installed": False,
        "paddle_version": None,
        "compiled_with_cuda": False,
        "device_count": 0,
        "configured_device": configured_device,
        "memory_used_mb": None,
        "memory_total_mb": None,
        "error": None,
    }
    try:
        import paddle

        result["paddle_installed"] = True
        result["paddle_version"] = paddle.__version__
        result["compiled_with_cuda"] = bool(paddle.is_compiled_with_cuda())
        result["device_count"] = int(paddle.device.cuda.device_count())
        result["available"] = result["compiled_with_cuda"] and result["device_count"] > 0
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    try:
        completed = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            check=True,
            text=True,
            timeout=1,
        )
        first_line = completed.stdout.splitlines()[0]
        used, total = (int(value.strip()) for value in first_line.split(",", maxsplit=1))
        result["memory_used_mb"] = used
        result["memory_total_mb"] = total
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError, IndexError, ValueError):
        pass
    return result
