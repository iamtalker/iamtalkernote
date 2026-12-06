# iamtalkernote (PC)

먼저 README.md 를 읽는다. 짝 저장소: ../iamtalkernote-android (노트 파일 형식을 공유하므로 한쪽을 바꾸면 다른 쪽도 확인).

## 시험
- `tools/test_*.py` 는 각각 따로 도는 스크립트다. 실제 Tk 창을 띄우므로 사용자가 다른 작업(게임 등) 중이면 돌리지 않는다.
- 통과시키려고 기존 검증을 약화하거나 지우지 않는다.

## 릴리스
- `tools/release.py` 로 한다(손으로 빌드·태그·게시하지 않는다). `app/version.py` 의 버전을 올려 커밋한 뒤 `py -3 tools/release.py`(시험·exe 빌드·실행 확인까지만). 게시는 `--publish --notes 파일.md`.
- 사용자가 릴리스·push 를 명시적으로 요청하기 전에는 `--publish` 를 하지 않는다.
- 시험 중 창이 뜨고 화면이 바뀐다. 한글이 깨지면 `PYTHONUTF8=1`.
- 릴리스 뒤 README 의 "아직 하지 않은 일" 기준 버전을 갱신한다.
