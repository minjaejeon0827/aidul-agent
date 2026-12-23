"""음성 기능(2026-12-23): 받아쓰기(STT, gpt-live-transcribe)와 AI 낭독(TTS, gpt-realtime-2.1-mini).

구성(설계 근거: docs/VOICE_AND_TONE.md):
    - text.py      낭독할 글 다듬기(이모지·숫자), 받아쓴 글 정리, 낭독 일치 검사(TranscriptGate)
    - tickets.py   낭독 이용권(서버가 서명한 글만 읽어 줌 — 아무 글이나 읽히는 데 쓰지 못하게)
    - realtime.py  OpenAI Realtime WebSocket 어댑터(연결·오류 분류)
    - relay.py     받아쓰기 중계(브라우저 ↔ OpenAI, 중재자)
    - speaker.py   낭독 합성(전략: OpenAI) + 일치 검사
    - service.py   퍼사드(라우터는 이 클래스만 부름) — 동시 사용·하루 상한·사용 기록

음성은 어디에도 저장하지 않습니다(메모리로 지나가기만 함). 남기는 것은 길이·글자 수·성공 여부 같은 숫자뿐입니다.
"""
