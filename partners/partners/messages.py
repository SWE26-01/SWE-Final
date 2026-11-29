"""What the agents say in the phone chat: one fixed Korean sentence per situation.

Each template takes only conclusion labels (the same labels the LLM sees), so the fallback text
can never carry a raw record. `PURPOSES` tells the LLM what the message is for.

The advice a person asks for in chat (chat.py `menu`, `workout_advice`, `health_summary`) is built
from that person's own records, so it is never worded by the LLM; `DISCLAIMER` closes every health
summary, as in the phone app.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

Labels = dict[str, Any]

DISCLAIMER = "건강 안내는 참고용이고 진단·약 조절은 의료진과 상의하세요."


def _meal(labels: Labels) -> str:
    if labels.get("meal_balance") != "carb_heavy":
        return "균형 잡힌 식사였어요. 지금처럼 드시면 좋아요."
    text = "탄수화물이 많은 저녁이었어요."
    if labels.get("glucose_trend") == "rising_fast":
        text += " 건강 에이전트가 혈당이 빠르게 오르고 있다고 알려 왔어요."
    if labels.get("announcement") == "played":
        text += " 거실에 식후 안내 방송을 틀었어요."
    return text + " 식사 후 가볍게 움직이면 좋아요."


def _plan(labels: Labels) -> str:
    text = ""
    if isinstance(labels.get("minutes_since_meal"), int):
        text = f"식사하고 {labels['minutes_since_meal']}분이 지났어요. "
    text += "건강 에이전트가 지금은 무리하지 않는 게 좋겠다고 해요. "
    text += (
        f"오늘은 하체 근력 대신 식후 걷기 {labels['walk_min']}분과 "
        f"스트레칭 {labels['stretch_min']}분을 추천해요. "
        f"근력 운동은 내일 {labels['strength_at']}에 {labels['strength_min']}분으로 옮길게요."
    )
    return text


def _keep(labels: Labels) -> str:
    return f"몸 상태가 괜찮대요. 오늘은 계획대로 하체 근력 {labels['minutes']}분을 해요."


def _result(done: str, partial: str) -> Callable[[Labels], str]:
    def text(labels: Labels) -> str:
        code = labels.get("reason_code")
        if code == "OK":
            return done
        if code == "PARTIAL":
            return partial
        return "집 기기를 준비하지 못했어요. 집 연결을 확인해 주세요."

    return text


def _pace(labels: Labels) -> str:
    zone = labels.get("heart_rate_zone")
    if zone == "above_target":
        return (
            "심박이 목표 범위보다 높아요. "
            "운동 에이전트에게 알려서 걷기 속도를 조금 늦추도록 했어요."
        )
    if zone == "below":
        return "심박이 목표 범위보다 낮아요. 조금 더 힘차게 걸어도 괜찮아요."
    return "심박이 목표 범위 안에 있어요. 지금 속도를 유지해요."


def _relax(labels: Labels) -> str:
    return (
        "오늘 스트레스가 높은 편이에요. 운동도 끝났으니 "
        f"{labels['guide_min']}분 정도 호흡 가이드로 쉬어 보면 어때요?"
    )


def _bedtime(labels: Labels) -> str:
    if labels.get("reason_code") != "OK":
        return "잘 준비를 하다가 일부 기기를 바꾸지 못했어요. 침실을 한 번 확인해 주세요."
    return (
        "잘 준비를 해 둘게요. 침실 조명을 끄고 에어컨을 "
        f"{labels['ac_temperature']}도로 켠 다음 수면 모드로 바꿨어요."
    )


def _morning_diet(labels: Labels) -> str:
    if labels.get("announcement") == "played":
        return (
            "좋은 아침이에요. 오늘 아침은 단백질 위주로 드시면 좋아요. "
            "거실 안내 방송으로도 알려 드렸어요."
        )
    return (
        "좋은 아침이에요. 지금은 거실 안내 방송을 할 수 없어서 메시지로 알려 드려요. "
        "오늘 아침은 단백질 위주로 드시면 좋아요."
    )


def _morning_workout(labels: Labels) -> str:
    if labels.get("body_state") != "ok":
        return (
            "좋은 아침이에요. 아직 무리하지 않는 게 좋겠대요. 오늘 아침은 가벼운 스트레칭만 해요."
        )
    return (
        "좋은 아침이에요. 몸 상태가 괜찮대요. 어제 옮긴 하체 근력 운동 "
        f"{labels['minutes']}분을 {labels['at']}에 시작해요."
    )


def _help(labels: Labels) -> str:
    text = (
        f"저는 {labels['agent']}예요. {labels['kinds']} 기록을 보여 드리거나 "
        "새로 적어 둘 수 있어요. "
        f"예를 들어 '{labels['read_example']}' 또는 '{labels['write_example']}'라고 말해 보세요."
    )
    if labels.get("ask_example"):
        text += f" '{labels['ask_example']}'처럼 물어보면 추천도 해 드려요."
    return text


TEMPLATES: dict[str, Callable[[Labels], str]] = {
    "chat.help": _help,
    "meal.notice": _meal,
    "plan.proposal": _plan,
    "plan.keep": _keep,
    "walk.result": _result(
        "걷기 준비를 마쳤어요. TV에 걷기 영상을 틀고 조명은 밝게, 음악은 경쾌하게 맞췄어요.",
        "걷기 준비 중 일부 기기를 바꾸지 못했어요. 나머지는 준비해 두었어요.",
    ),
    "pace.notice": _pace,
    "relax.proposal": _relax,
    "relax.result": _result(
        "호흡 가이드를 준비했어요. 조명은 은은하게, 음악은 차분하게 바꿨어요.",
        "호흡 가이드 준비 중 일부 기기를 바꾸지 못했어요. 나머지는 준비해 두었어요.",
    ),
    "bedtime.notice": _bedtime,
    "morning.diet": _morning_diet,
    "morning.workout": _morning_workout,
    "decision.declined": lambda labels: "알겠어요. 이번 제안은 하지 않을게요.",
    "decision.expired": lambda labels: "제안 시간이 지나서 취소했어요.",
}

PURPOSES: dict[str, str] = {
    "chat.help": (
        "사람이 에이전트에게 말을 걸었지만 기록 보기·적기·추천 요청이 아닐 때, "
        "할 수 있는 일을 알려 주는 답"
    ),
    "meal.notice": "저녁 식사 직후 식단 에이전트가 보내는 식사 알림",
    "plan.proposal": (
        "운동 에이전트가 오늘 운동 계획을 바꾸자고 제안하는 메시지(수락·거절 버튼은 따로 붙는다)"
    ),
    "plan.keep": "운동 에이전트가 오늘 계획대로 운동하자고 알리는 메시지",
    "walk.result": "사람이 수락한 걷기 준비를 마친 결과",
    "pace.notice": "운동 중 건강 에이전트가 보내는 심박 알림",
    "relax.proposal": "건강 에이전트가 쉬는 시간을 제안하는 메시지(수락·거절 버튼은 따로 붙는다)",
    "relax.result": "사람이 수락한 호흡 가이드 준비를 마친 결과",
    "bedtime.notice": "건강 에이전트가 잘 준비를 해 두었다는 알림",
    "morning.diet": "다음 날 아침 식단 에이전트의 아침 식사 안내",
    "morning.workout": "다음 날 아침 운동 에이전트의 운동 안내",
    "decision.declined": "사람이 제안을 거절했을 때의 답",
    "decision.expired": "제안이 만료되었을 때의 답",
}
