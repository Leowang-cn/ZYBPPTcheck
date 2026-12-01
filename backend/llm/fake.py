"""Deterministic OCR and review adapter for exercising the pipeline shape."""

from __future__ import annotations


class FakeLLM:
    def ocr(self, width: int, height: int) -> dict[str, object]:
        x0 = max(0, int(width * 0.15))
        y0 = max(0, int(height * 0.18))
        x1 = min(width, max(x0 + 1, int(width * 0.62)))
        y1 = min(height, max(y0 + 1, int(height * 0.30)))
        return {
            "blocks": [
                {
                    "id": "b1",
                    "text": "演示 OCR 文本",
                    "bbox": [x0, y0, x1, y1],
                    "type": "text",
                }
            ]
        }

    def review(self, ocr_result: dict[str, object]) -> dict[str, object]:
        blocks = ocr_result.get("blocks", [])
        if not blocks:
            return {"issues": []}
        return {
            "issues": [
                {
                    "category": "其他",
                    "severity": "low",
                    "original_text": blocks[0]["text"],
                    "problem": "FakeLLM 固定审核问题",
                    "reason": "阶段 2 流水线占位结果",
                    "suggestion": "人工复核",
                    "block_ids": [blocks[0]["id"]],
                }
            ]
        }
