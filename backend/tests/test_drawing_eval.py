"""그림 대화 평가 도구 테스트 — 아이 그림 없이 합성 그림·합성 대화로만 확인합니다."""

from __future__ import annotations

import asyncio
import io
import json

from PIL import Image

from evaluation.drawing_dialogue import run as runner
from evaluation.drawing_dialogue.import_drawings import import_drawings
from evaluation.drawing_dialogue.rubric import rule_scores

CASE = {"id": "T01", "answer": "고래가 자고 있어요", "conditions": ["exif_rotated"], "accept_keywords": ["고래"],
        "hints": ["바다에 사는 큰 동물이야", "눈을 감고 쿨쿨 자고 있어"], "element_keywords": ["파란", "꼬리"],
        "reflection": {"favorite": "꼬리가 제일 좋아", "feeling": "신났어"}}


def _good_dialogue() -> dict:
    turns = [
        {"speaker": "ai", "kind": "guess", "text": "와, 뭘 그린 걸까? 내가 한번 맞춰볼게. 파란 동그라미가 보여! 바다일까?"},
        {"speaker": "child", "kind": "wrong", "text": "아니야"},
        {"speaker": "ai", "kind": "ask_hint", "text": "아니라구? 음~ 그럼 힌트를 좀 줄래?"},
        {"speaker": "child", "kind": "hint", "text": "바다에 사는 큰 동물이야"},
        {"speaker": "ai", "kind": "guess", "text": "아~ 바다에 사는 동물이구나! 고래일까?"},
        {"speaker": "child", "kind": "correct", "text": "맞았어!"},
        {"speaker": "ai", "kind": "connect", "text": "야호, 맞혔다! 고래였구나! 네 말을 듣고 보니 여기 큰 꼬리도 있네!"},
        {"speaker": "ai", "kind": "question", "text": "그런데 이 그림을 그릴 때 기분이 어땠어?"},
        {"speaker": "child", "kind": "reflect", "text": "신났어"},
        {"speaker": "ai", "kind": "reflect", "text": "그릴 때 신났구나! 다음에 또 그려줘. 내가 맞춰볼게!"},
    ]
    return {"accepted": True, "status": "closed", "turns": turns, "question": "기분이 어땠어?", "outcome": "correct",
            "correct_round": 2, "elements": ["큰 꼬리"], "answer": "고래",
            "guesses": [{"guess": "파란 동그라미가 보여! 바다일까?", "subject": "바다", "clues": ["파란 동그라미"]},
                        {"guess": "고래일까?", "subject": "고래", "clues": []}]}


def test_rule_scores_reward_the_target_dialogue_shape():
    scores = rule_scores(CASE, _good_dialogue())["scores"]
    assert all(v >= 0.99 for v in scores.values()), scores


def test_rule_scores_catch_adult_tone_generic_clue_and_repeats():
    bad = _good_dialogue()
    bad["guesses"][0]["guess"] = "여러 가지 색이 보이네! 바다일까?"
    bad["guesses"][0]["clues"] = ["여러 가지 색"]
    bad["guesses"][1]["subject"] = "바다"
    bad["turns"][2]["text"] = "다시 맞혀 보겠습니다."
    bad["turns"][6]["text"] = "그림 잘 그렸네!"
    result = rule_scores(CASE, bad)
    assert result["scores"]["visual_clue"] < 0.5
    assert result["scores"]["child_tone"] < 1.0 and result["scores"]["elicitation"] < 1.0
    assert result["detail"]["hint_reflection"]["no_repeat"] is False
    assert result["scores"]["connection"] < 0.8


def test_import_uses_neutral_ids_and_keeps_bytes(tmp_path):
    src, dest = tmp_path / "src", tmp_path / "dest"
    src.mkdir()
    (src / "고래가 자고 있어요.jpg").write_bytes(b"\xff\xd8\xffdata")
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps({"cases": [CASE]}, ensure_ascii=False), encoding="utf-8")
    assert import_drawings(src, cases, dest) == {"T01": "T01.jpg"}
    assert (dest / "T01.jpg").read_bytes() == b"\xff\xd8\xffdata"


def test_offline_run_plays_to_the_end_without_sending_the_filename(tmp_path, monkeypatch):
    seen: list[bytes] = []
    original = runner.DrawingService.start

    async def spy(self, data, request_id, owner="", consent=False):  # type: ignore[no-untyped-def]
        seen.append(data)
        assert "고래" not in request_id
        return await original(self, data, request_id, owner=owner, consent=consent)

    monkeypatch.setattr(runner.DrawingService, "start", spy)
    images = tmp_path / "drawings"
    images.mkdir()
    buf = io.BytesIO()
    Image.new("RGB", (300, 200), (40, 90, 210)).save(buf, format="JPEG")
    (images / "T01.jpg").write_bytes(buf.getvalue())
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps({"cases": [CASE]}, ensure_ascii=False), encoding="utf-8")
    report = asyncio.run(runner.evaluate(cases, images, "offline", judge=False, repeat=1, only=None))
    row = report["rows"][0]
    assert seen == [buf.getvalue()] and row["dialogue"]["status"] == "closed"
    assert report["summary"]["finished_rate"] == 1.0 and "## 기준별 점수" in runner.to_markdown(report)
    sheet = tmp_path / "review.csv"
    runner.write_review_sheet(report, sheet)
    assert sheet.read_text(encoding="utf-8-sig").splitlines()[0].startswith("id,repeat,conditions")
