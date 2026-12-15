# 데모 영상

| 파일 | 형식 | 길이·크기 | 비고 |
|---|---|---|---|
| `aidul_demo.mp4` | H.264 1920×1080 30fps + AAC 해설 | 2분 58초 · 6.7MB | 한국어 AI 음성 해설 + 자막 |
| `aidul_demo.gif` | GIF 1280×720 10fps | 2분 58초 · 7.7MB | 소리 없음(자막으로 내용 확인) |

모든 화면은 실제로 실행한 서비스(FastAPI + 빌드된 React 화면 + MySQL 8 + Redis, 오프라인 LLM 엔진)에서 Playwright 로 조작하며 찍었습니다. 연출용으로 만든 화면은 제목·MCP 요약·결과 요약·마무리 4장뿐이고, 그 안의 숫자와 MCP 호출 결과는 실제 실행 결과에서 옮겼습니다.

## 구성(10장면, 23구간)

| 장면 | 내용 |
|---|---|
| 1 | 제목 |
| 2 | 로그인(속도 제한·잠금 설명) |
| 3 | 오늘의 문장: 요약 입력 → 책갈피 카드(원문·출처·번역 표기·선정 이유) → 다른 문장 보기 |
| 4 | 카드 이미지 비동기 생성·내려받기, 리포트에 담기(재추천 없음) |
| 5 | 위기 신호 → 도움 기관 안내, 범위 밖 → 결과 없음, 프롬프트 공격 → 차단 |
| 6 | 무슨 그림일까: 미리보기 → 첫 추측 → 힌트 → 두 번째 추측 → 맞았어 |
| 7 | 세 번 모두 틀림 → 정답 묻기 → 공개·마무리 |
| 8 | MCP 서버(설정 예, 실서버 스모크 결과) |
| 9 | 평가·테스트 결과(오프라인 엔진 기준임을 밝힘) |
| 10 | 마무리 |

## 해설 음성에 대해(밝혀 둘 점)

- 음성은 오픈소스 한국어 TTS 모델 **vits-mimic3-ko_KO-kss_low**(KSS 데이터셋 기반, k2-fsa/sherpa-onnx 배포본)를 **sherpa-onnx 1.13** 으로 합성했습니다.
- sherpa-onnx 는 ONNX Runtime 을 씁니다. 과제의 "ONNX 사용 금지"는 서비스 구현 기술에 대한 조건이라고 보고, **영상 제작에만, 서비스 코드·`requirements*.txt`·Docker 이미지와 분리된 별도 가상환경**에서 썼습니다. 서비스는 ONNX 에 전혀 의존하지 않습니다.
- 이 해석이 맞지 않다면 아래 명령으로 ONNX 없이(espeak-ng) 다시 만들 수 있습니다. 음질은 기계음에 가깝습니다.

```bash
# ONNX 없이 해설 음성 만들기(대체)
espeak-ng -v ko -s 165 -w seg00.wav "아이들 에이전트 데모입니다. …"
```

- 모델 라이선스와 KSS 데이터셋 이용 조건은 배포처 안내를 따르며, 상업 배포용 영상이라면 사용 전 다시 확인하세요.

## 다시 만들기

```bash
# 0) 서비스 실행(데모 계정: capture.py 는 환경 변수 DEMO_PASSWORD, 없으면 0000 으로 로그인)
cd backend && python -m uvicorn app.main:app --port 8000 &
cd ..
# 1) 화면 캡처(JPEG q92, 1536×752 @1.25x → 1920×940)
python demo/tools/capture.py
# 2) 자막 띠 합성(1920×1080)
python demo/tools/compose.py
# 3) 해설 음성(별도 가상환경)
python -m venv /tmp/ttsvenv && /tmp/ttsvenv/bin/pip install "sherpa-onnx<2" soundfile numpy
curl -L -o /tmp/ko.tar.bz2 https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-mimic3-ko_KO-kss_low.tar.bz2
mkdir -p /tmp/tts && tar xjf /tmp/ko.tar.bz2 -C /tmp/tts
/tmp/ttsvenv/bin/python demo/tools/narration_tts.py
# 4) 장면별 인코딩 → 이어 붙이기 → 해설 합치기
/tmp/ttsvenv/bin/python demo/tools/render.py
ffmpeg -i demo/tools/work/scenes/video.mp4 -i demo/tools/work/audio/narration.wav -map 0:v -map 1:a \
  -c:v copy -c:a aac -b:a 160k -ar 44100 -movflags +faststart demo/aidul_demo.mp4
# 5) GIF(2패스 팔레트)
ffmpeg -i demo/aidul_demo.mp4 -vf "fps=10,scale=1280:-1:flags=lanczos,palettegen=max_colors=128:stats_mode=diff" /tmp/palette.png
ffmpeg -i demo/aidul_demo.mp4 -i /tmp/palette.png -lavfi "fps=10,scale=1280:-1:flags=lanczos[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle" -loop 0 demo/aidul_demo.gif
```
