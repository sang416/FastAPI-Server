# 홈 챗봇 작업 안내

FastAPI + Ollama + MCP + PostgreSQL 챗봇. 기능, 설정, 폴더 구조는 README.md에, 기능별로 볼 파일은 `chatbot/__init__.py`에, API와 이벤트 형식은 `agent_main.py` 맨 위에 있다. 먼저 읽는다.

답변, 코드 주석, 화면 글은 한국어로 쓴다. 답변은 쉽고 짧게 한다.

## 실행 중인 서버

이 폴더의 코드가 그대로 공개 서비스(Cloudflare Tunnel → `127.0.0.1:8000`)로 돌고 있다. 서버는 사용자가 터미널에서 `--reload`로 켜 둔 것이다.

- 8000번 서버를 끄거나 다시 시작하지 않는다. 내가 켠 프로세스만 끈다.
- `.py`를 저장하면 서버가 다시 뜬다. 문법이 틀린 채로 저장하면 서비스가 멈춘다.
- HTML, CSS, JS는 저장하면 바로 사용자에게 보인다.
- `config.json`과 `mcp_servers.json`은 서버가 다시 뜰 때 적용된다. 그것만 고쳤으면 적용 방법을 사용자에게 알린다.

## 고치는 순서

1. 프로젝트를 임시 폴더로 복사한다. `.git`, `.env`, `uploads`, `notes`, `downloads`, `logs`는 뺀다.
2. 복사본에서 고치고 Ruff 검사와 테스트를 통과시킨다.
3. 바뀐 파일만 프로젝트로 옮긴다. `.py`가 아닌 파일을 먼저, `.py`를 마지막에 옮긴다.
4. 프로젝트에서 테스트를 다시 돌리고 `http://127.0.0.1:8000/login`이 200인지 본다.

글 한 줄처럼 작은 수정은 바로 해도 된다.

## 테스트

```bash
ruff check --no-cache --select E9,F .
~/python/.venv/bin/python -m unittest
```

- Ruff는 문법 오류, 정의하지 않은 이름, 쓰지 않는 `import`와 변수를 찾는다. `.py`를 고쳤으면 프로젝트로 옮기기 전에 반드시 돌린다. 아주 작은 수정도 마찬가지다.
- `--select`를 빼면 `Depends(...)`나 `except Exception`처럼 일부러 쓴 코드까지 경고한다. 그 경고를 없애려고 코드를 고치거나 `--fix`를 전체에 돌리지 않는다.
- Ruff는 Homebrew로 설치한 개발용 도구다. `requirements.txt`에 넣지 않는다.
- 화면을 고쳤으면 복사본을 다른 포트(예: 8765)로 띄워 헤드리스 Chrome으로 데스크톱(1400px)과 휴대폰(390px) 폭을 모두 본다. 메뉴는 760px 이하에서 휴대폰 모양이 된다.
- `.env`가 없으면 로그인이 꺼지고 모두 소유자로 처리된다. 그래서 복사본이 실제 대화 DB에 쓰지 않도록 `DATABASE_URL=postgresql:///no_such_db`로 띄운다. DB가 필요하면 시험용 DB를 만들고 끝나면 지운다.
- 로그인한 실제 화면은 직접 볼 수 없다. 확인하지 못한 것은 못 했다고 말한다.
- Node는 없다. 화면은 빌드 과정 없는 순수 JS다.

## 채점

- 프롬프트, 모델, `agent.py`처럼 답변의 질을 바꾸는 것을 고쳤으면 고치기 전과 후를 `python -m evals run 이름`으로 재고 `compare`로 비교한다. 쓰는 법은 `evals/__init__.py`에 있다.
- 복사본에서 돌린다. 같은 Ollama를 쓰므로 도는 동안 사용자의 답변이 느려지고, 채점 모델을 올리느라 기본 모델이 내려간다.
- 점수를 올리려고 `evals/questions.json`의 질문이나 기준을 고치지 않는다. 기준이 틀렸으면 고치고, 비교할 결과를 모두 다시 채점한다.

## 지킬 것

- 커밋과 push는 사용자가 요청할 때만 한다.
- GitHub 저장소는 공개다. 커밋 전에 비밀번호, 키, 이메일 주소, 접속 기록이 들어가지 않았는지 검사한다.
- `.env`의 값을 출력하지 않는다. 항목 이름만 말한다.
- Google 계정이 있으면 누구나 로그인할 수 있다. 대화, 노트, 첨부를 다루는 코드는 반드시 `user_id`로 나눈다. 예외는 공유 링크(`/share/…`) 하나뿐이다.
- 새로운 데이터를 저장하거나 외부로 보내게 되면 `static/public/privacy.html`의 한국어와 영어를 모두 고친다.
- 기능이 바뀌면 README.md도 고친다.

## 알아 둘 것

- 화면의 외부 라이브러리는 `static/vendor/`에 받아 두고 쓴다. 손으로 고치지 않고 `chatbot/vendor.py`로 받는다(버전 올리는 법은 그 파일 맨 위). 다른 사이트의 스크립트는 보안 정책(`agent_main.py`의 CHAT_POLICY)이 막는다.
- KaTeX 버전은 `chatbot/vendor.py`, `static/index.html`, `static/public/share.html`, `mcp_servers/files.py`(인포그래픽도 이것을 쓴다)에 있다. 올릴 때는 모두 같이 바꾸고 `chatbot/katex_commands.txt`도 다시 만든다(방법은 그 파일 맨 위). 버전이 서로 다르면 `tests/test_latex.py`가 실패한다.
- pgvector는 PostgreSQL 17용으로 직접 빌드한 것이라, PostgreSQL을 올리면 다시 빌드해야 할 수 있다.
- 기본 모델은 큰 모델이라 처음 부를 때 30초쯤 걸린다. 멈춘 것으로 보지 않는다.
