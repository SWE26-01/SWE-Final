"""Chat sentences: Claude Haiku (OpenRouter) words them from conclusion labels only.

Decisions are made by the rules; the LLM only phrases a sentence the template already says. It
sees the labels, the purpose and the fixed sentence, never a raw record. Its answer must pass
`guard()` (no number that is not in the labels, no health units, no diagnosis or medication
words); otherwise, or on any error or after 4 seconds, the fixed sentence is used. Answers are
cached per (message, labels). PARTNER_LLM=off uses the fixed sentences only. Texts are never
logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import OrderedDict
from typing import Any

import httpx

from .messages import PURPOSES, TEMPLATES

log = logging.getLogger(__name__)

MAX_CHARS = 200
_NUMBER = re.compile(r"\d+")
_HEALTH_UNIT = re.compile(
    r"\d+(?:[.,]\d+)?\s*(?:mg\s*/\s*dl|mmol(?:\s*/\s*l)?|mmhg|mg|bpm|kcal|cal|kg|g|%|퍼센트|"
    r"칼로리|킬로칼로리|그램|킬로그램|밀리그램|회/분)(?![a-z])",
    re.IGNORECASE,
)
_FORBIDDEN = (
    "진단", "처방", "투약", "복용", "인슐린", "당뇨", "질환", "질병", "치료", "약물",
    "약을", "약은", "약이", "약도", "혈당약", "병원",
    "diagnos", "medic", "insulin", "prescri", "diabet", "dose", "drug", "pill",
)  # fmt: skip
_MEDICINE = re.compile(r"(?<![가-힣])약(?![가-힣])")  # 약 as a word of its own


def allowed_numbers(labels: dict[str, Any], template: str) -> set[str]:
    return set(_NUMBER.findall(json.dumps(labels, ensure_ascii=False) + " " + template))


def guard(text: str, allowed: set[str]) -> bool:
    """True if `text` may be shown: short, no foreign numbers, no units, no medical advice."""
    if not text or len(text) > MAX_CHARS:
        return False
    if _HEALTH_UNIT.search(text) or _MEDICINE.search(text):
        return False
    lowered = text.lower()
    if any(word in lowered for word in _FORBIDDEN):
        return False
    return all(n in allowed for n in _NUMBER.findall(text))


def tidy(text: str) -> str:
    text = " ".join(text.split())
    text = re.sub(r"^(메시지|답변|message)\s*[:：]\s*", "", text, flags=re.IGNORECASE)
    return text.strip().strip("\"'“”‘’").strip()


SYSTEM = (
    "너는 스마트홈 휴대폰 앱의 대화 화면에 '{display}'가 보내는 짧은 한국어 메시지를 쓴다.\n"
    "- 주어진 결론 라벨과 참고 문장의 뜻만 담아 1~2문장, 100자 안팎의 해요체로 쓴다.\n"
    "- 숫자는 라벨과 참고 문장에 있는 것만 쓴다.\n"
    "- 측정값, 단위(mg/dL, bpm, kcal, g, %), 음식 이름은 쓰지 않는다.\n"
    "- 진단, 병, 약, 치료 이야기는 하지 않는다.\n"
    "- 이모지, 따옴표, 머리말 없이 메시지 본문만 쓴다."
)


class Composer:
    def __init__(
        self,
        *,
        enabled: bool,
        api_key: str | None,
        model: str,
        base_url: str,
        http: httpx.AsyncClient,
        timeout: float = 4.0,
        cache_size: int = 256,
    ) -> None:
        self.enabled = enabled and bool(api_key)
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.http = http
        self.timeout = timeout
        self.cache: OrderedDict[tuple[str, str], str] = OrderedDict()
        self.cache_size = cache_size
        self.calls = 0

    async def compose(self, key: str, labels: dict[str, Any], display: str) -> str:
        fixed = TEMPLATES[key](labels)
        if not self.enabled:
            return fixed
        cache_key = (key, json.dumps(labels, sort_keys=True, ensure_ascii=False))
        if cache_key in self.cache:
            self.cache.move_to_end(cache_key)
            return self.cache[cache_key]
        try:
            text = tidy(
                await asyncio.wait_for(self._ask(key, labels, display, fixed), self.timeout)
            )
        except (TimeoutError, httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as e:
            log.warning("llm %s: %s, using the fixed sentence", key, e.__class__.__name__)
            return fixed
        if not guard(text, allowed_numbers(labels, fixed)):
            log.warning("llm %s: answer refused by the guard, using the fixed sentence", key)
            return fixed
        self.cache[cache_key] = text
        if len(self.cache) > self.cache_size:
            self.cache.popitem(last=False)
        return text

    async def _ask(self, key: str, labels: dict[str, Any], display: str, fixed: str) -> str:
        self.calls += 1
        prompt = (
            f"상황: {PURPOSES[key]}\n"
            f"결론 라벨: {json.dumps(labels, ensure_ascii=False, sort_keys=True)}\n"
            f"참고 문장: {fixed}"
        )
        res = await self.http.post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={
                "model": self.model,
                "temperature": 0,
                "max_tokens": 200,
                "messages": [
                    {"role": "system", "content": SYSTEM.format(display=display)},
                    {"role": "user", "content": prompt},
                ],
            },
            timeout=self.timeout,
        )
        res.raise_for_status()
        content = res.json()["choices"][0]["message"]["content"]
        if not isinstance(content, str):
            raise TypeError("content is not text")
        return content
