<p align="center"><img src="logo.png" width="96" alt="홈 챗봇 로고"></p>

# 홈 챗봇

내 컴퓨터에서 돌아가는 AI 챗봇입니다. [Ollama](https://ollama.com)로 모델을 직접 실행하고, [MCP](https://modelcontextprotocol.io) 도구로 웹 검색, 문서 읽기, 노트 저장, 이전 대화 검색을 합니다.

FastAPI · Ollama · MCP · PostgreSQL · 순수 HTML/CSS/JavaScript(빌드 과정 없음)

## 할 수 있는 일

- **도구를 쓰는 답변**: 모델이 필요한 도구를 골라 부르고, 그 결과로 답합니다. 과정은 화면에 단계별로 보입니다.
- **입력창**: PC에서는 Enter로 보내고 Shift+Enter로 줄을 바꿉니다. 휴대폰과 태블릿에서는 Enter가 줄바꿈이고, 전송 버튼을 눌러야 보냅니다.
- **끊겨도 이어지는 답변**: 휴대폰에서 화면을 벗어나거나 다른 앱을 띄워도 서버는 답변을 계속 만들고, 돌아오면 이어서 보여 줍니다.
- **답변 중지**: 답변을 만드는 동안 전송 버튼이 중지 버튼이 됩니다. 누르면 답변 만들기를 멈추고 바로 다음 질문을 받습니다. 그때까지 나온 글은 화면에 남아 이어서 물을 수 있지만, 대화이력에는 저장하지 않습니다.
- **문서와 이미지 첨부**: PDF, DOCX, PPTX, XLSX, TXT, JSON, MD 파일을 읽습니다. PPTX와 XLSX는 안의 표, 차트 수치, 그림까지 읽습니다. 이미지는 이미지를 볼 수 있는 모델에서만 동작합니다.
- **웹 검색**: API 키 없이 검색하고, 답변에 출처를 답니다. 검색 결과 가운데 앞의 몇 개는 페이지를 미리 열어 질문과 가까운 본문까지 모델에게 보여 줍니다(`config.json`의 `tools.web.excerpt_pages`를 `0`으로 하면 끕니다). 출처 목록은 모델이 아니라 서버가 찾은 주소 그대로 붙입니다. 본문의 출처 번호 `[1]`을 누르면 그 웹페이지가 새 탭에서 열립니다. 화면에서 켜고 끌 수 있습니다.
- **정확한 계산**: 확률, 개수 세기, 이자, 날짜 차이처럼 계산이 필요한 질문은 모델이 짧은 파이썬 코드를 써서 실행하고, 나온 값으로 답합니다. 코드는 파일과 인터넷에 접근할 수 없는 격리된 곳에서만 실행됩니다(macOS 전용).
- **이전 대화 참조**: PostgreSQL에 저장된 지난 대화를 참고합니다.
- **대화이력**: 왼쪽 메뉴에서 지난 대화를 골라 다시 보고 이어서 질문합니다. 첨부했던 이미지는 저장하지 않으므로 다시 보이지 않습니다. 대화마다 추가 메뉴(마우스는 `⋯`, 휴대폰은 길게 누르기)에서 고정, 공유, 삭제를 할 수 있습니다. 목록 맨 위의 **검색**을 누르고 단어나 문구를 쓰면 제목이나 질문·답변에 그 글이 들어 있는 대화만 보입니다(쓴 그대로 찾고 대문자와 소문자는 가리지 않습니다). **전체 삭제**는 고정한 대화만 남기고 자기 대화를 모두 지웁니다(지울 개수를 보여 주고 한 번 더 묻습니다). `/file`과 `/remote`에서 입력한 것과 결과도 남습니다.
- **대화 공유**: 링크를 아는 사람은 로그인 없이 그 대화를 읽을 수 있습니다. 공유를 누른 때까지의 대화만 보이며, 같은 대화에서 공유를 다시 누르면 나오는 '공유 취소'로 링크를 없앱니다.
- **성경 검색**: 질문을 `/bible`로 시작하면 개역한글 성경에서 먼저 찾아, 찾은 구절을 장절과 함께 인용해 답합니다. 장절(`요 3:16`), 낱말, 뜻으로 찾습니다.
- **인포그래픽**: 옵션에서 인포그래픽을 켜거나 질문을 `/info`로 시작하면, 답변과 함께 내용을 정리한 PNG 그림을 한 장 그려 줍니다. 연대표, 흐름도, 비교, 표, 차트, 함수 그래프, 수식, 코드 등을 주제에 맞게 섞으므로 분야를 가리지 않습니다.
- **옵션 명령어**: 메뉴를 열지 않고 채팅창에서 옵션을 켜고 끕니다. 웹 검색 `/web`, 성경 우선 `/bible`, 인포그래픽 `/info`, 답변 점검 `/check`, 추론 과정 보기 `/view`, 음성 출력 `/voice`를 쓰면 켜지고, `/web off`처럼 `off`를 붙이면 꺼집니다. `/bible 질문`과 `/info 질문`은 그 질문에만 적용됩니다.
- **대화를 HTML로 저장**: `/html`만 쓰면 "지금까지 대화내용을 HTML로 저장해줘"라고 부탁한 것과 같습니다. 지금 열린 대화의 내용만 담고, 다른 대화의 기록은 쓰지 않습니다. 답변들에 달린 출처는 서버가 모아 파일 맨 아래에 모두 붙입니다(답변마다 겹치는 번호는 새 번호로 바꿉니다). 만든 파일은 답변의 내려받기 버튼으로 받습니다.
- **그림 그리기** (소유자 전용): "수채화로 고양이를 그려 줘"처럼 부탁하면 이미지 생성 모델(Z-Image Turbo)이 이 컴퓨터에서 JPG 그림을 한 장 그립니다. 포스터나 간판처럼 그림에 글자가 들어가면 한글을 잘 쓰는 모델(Ideogram 4.6)로 바꿔 그립니다. 1분 안팎(글자가 있으면 1분 30초쯤) 걸리고, 한 번에 한 장씩 그립니다. 모델이 그리지 않고 그렸다고 답하면 그 답을 지우고 다시 그리게 하며, 끝내 못 그리면 그렇게 알립니다. 수학 도식이나 그래프처럼 내용이 정확해야 하는 그림은 `/info`로 물으라고 안내합니다. 다른 사용자가 부탁하면 쓸 수 없다고 안내합니다.
- **음성으로 묻고 듣기** (소유자 전용. `config.json`의 `voice.open_to_all`이 `true`면 로그인한 누구나): 전송 버튼 왼쪽의 마이크를 누르고 "지금 말하세요"가 나오면(휴대폰은 떨림이나 짧은 소리로도 알립니다) 말한 뒤 다시 누르면, 말을 받아써서 바로 묻고 답변을 정해 둔 목소리로 읽어 줍니다. 답변이 나오는 대로 문장마다 읽으며, 읽는 동안 같은 버튼을 누르면 멈춥니다. 읽는 속도와 볼륨은 메뉴의 옵션에서 바꿉니다(처음 값은 `config.json`의 `voice.speed`와 `voice.volume`). 글로 물은 답변은 읽지 않지만, 옵션의 **음성 출력**을 켜면 글로 물어도 답변을 화면에 보여 주면서 읽어 줍니다. 녹음과 만든 소리는 저장하지 않고 밖으로 보내지 않습니다. 마이크는 https 주소나 `localhost`에서만 쓸 수 있습니다.
- **답변 점검**: 답을 내기 전에 질문, 도구 결과, 앞에서 부탁한 조건과 맞는지, 계산이 맞는지 모델이 추론을 켜고 한 번 더 확인합니다(선택). 틀렸거나 빠진 것이 있을 때만 다시 씁니다. `config.json`의 `agent.auto_check`를 `true`로 하면 꺼 두어도 계산, 첨부 문서, 출처 없는 웹 검색 답은 자동으로 확인합니다(처음 값은 `false`).
- **거짓말 검사**: 답변 점검을 켜지 않아도 답변마다 모델이 1초쯤 짧게 확인합니다. 도구 없이 날씨나 시세 같은 최신 정보를 단정했거나, 하지 않은 일(검색, 파일 저장, 그림 등)을 했다고 한 답이면 지우고 한 번 다시 답합니다. 다시 답해도 걸리면 확인이 필요하다는 안내를 붙입니다. 내용이 맞는지까지 보지는 않습니다. 끄려면 `config.json`의 `agent.quick_check`를 `false`로 합니다.
- **여러 사용자**: Google 계정으로 로그인하며, 대화, 노트, 첨부 문서가 사용자마다 나뉩니다.
- **모델 고르기**: Ollama에 설치된 모델 가운데 하나를 메뉴에서 골라 대화합니다. 기본값은 `config.json`의 `ollama.model`입니다.
- **외부 모델** (소유자 전용, 선택): 소유자의 모델 메뉴에만 OpenAI의 `gpt-6.1-terra`(Terra)와 Anthropic의 `claude-sonnet-5-6`(Claude)가 더 보입니다. 직접 고르면 그 대화의 앞 내용과 첨부 문서, 이미지, 읽은 노트까지 그 모델의 회사로 보내 답을 받습니다. 고르지 않은 다른 대화는 보내지 않으며, 지난 대화를 찾아야 하는 답변은 집 모델이 이어받습니다. 그 회사의 한 달 한도(`external.monthly_limit_usd`, 처음 값은 회사마다 10달러)에 닿거나 연결되지 않아도 집 모델이 이어서 답하고 화면에 알립니다. 거짓말 검사와 답변 점검은 늘 집 모델이 하며, 집 모델이 아직 메모리에 없으면 거짓말 검사는 건너뜁니다. 모델 메뉴에는 회사마다 이번 달에 쓴 금액과 계정에 남은 금액이 나옵니다. 계정의 잔액은 API 키로 알 수 없어서, `.env`에 `OPENAI_BALANCE=7.5 2026-01-31 19:00`(`ANTHROPIC_BALANCE`도 같습니다)처럼 적은 금액에서 그 시각부터 챗봇이 쓴 금액을 뺍니다. 충전했거나 실제 잔액과 어긋나면 결제 화면에서 본 금액과 시각을 새로 적습니다. 서버를 다시 띄우지 않아도 되고, 이번 달에 쓴 금액은 바뀌지 않습니다. PostgreSQL과 `.env`의 키(`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`)가 있어야 보이며, 키가 있는 회사의 모델만 나옵니다. 모델과 요금은 `external.models`에 적고, `external.enabled`를 `false`로 하면 모두 꺼집니다.
- **내 컴퓨터의 파일** (Google 계정으로 로그인한 소유자 전용): 채팅창에 `/file`을 치면 `config.json`의 `local.root`(처음 값 `~/python/00_webdev/FastAPI-Server`) 아래의 폴더 목록을 `ls -lha`처럼(숨김 파일은 이름만), `/file 경로`는 파일 내용을 보여 줍니다(`/file 경로 401`처럼 이어 보기). 이름만 쓰면 찾아 줍니다. 화면은 VS Code의 Dark+ 색이고, 파이썬·HTML·CSS·JavaScript·JSON·마크다운 파일은 글자에도 색을 입힙니다. `/remote [폴더]`를 치면 원격 제어가 시작되어, 메뉴에서 고른 모델이 파일을 찾고 읽고 고칠 내용을 만듭니다. 바뀌는 줄(같은 Dark+ 색, 넣는 줄은 초록·지우는 줄은 빨강)을 보고 **적용**을 눌러야 저장되며, 고치기 전 파일은 `backups/`에 남고 **되돌리기**를 할 수 있습니다. `/remote off`로 끝냅니다.
  - 허용한 폴더 밖, 숨김 파일(`.env`, `.ssh`, `.git` 등), 키와 비밀번호 파일, 가상환경, 이 챗봇의 첨부·노트·내려받기·접속 기록 폴더는 열지 않습니다. 앱 비밀번호로 로그인하면 쓸 수 없습니다.
  - 입력한 것과 결과(파일 내용, 답변, 제안한 수정)는 대화이력에 남아 다시 볼 수 있습니다. 중지하거나 오류가 난 질문도 남습니다. 파일 내용이 퍼지지 않도록 공유 링크, 다른 대화의 기억, 지난 대화 검색에서는 빠지고, 이력을 열어 이어서 물어도 모델에게 보내지 않습니다.
  - 원격 제어 중에는 파일 도구만 쓰고 웹 검색 같은 다른 도구는 쓰지 않습니다. 명령은 Ruff 검사와 시험(`run_checks`)만 실행합니다. 저장된 파일로 돌리므로 **적용**한 뒤 "검사해줘"라고 하세요. 시험은 저장된 코드를 실제로 실행하니 적용하기 전에 바뀌는 줄을 확인하세요. 외부 모델을 고르면 읽은 파일 내용이 그 회사(OpenAI 또는 Anthropic)로 갑니다.
  - 이 챗봇 자신의 코드도 고칠 수 있습니다. 적용하면 서비스에 바로 반영되므로, 파이썬과 JSON의 문법 오류는 저장 전에 막지만 실행 중에 나는 오류까지 막지는 못합니다. 서비스가 멈추면 컴퓨터에서 `backups/`의 파일로 되돌리세요.
- **컴퓨터 상태 표시**: CPU와 GPU의 최고 온도, 팬 속도, 소비전력, 사용 중인 메모리와 전체 메모리를 메뉴의 서버정보에서 1초마다 보여 줍니다(소유자에게만, Apple Silicon 맥에 `macmon`이 있을 때).
- **방 온도·습도·조도 표시**: 같은 공유기에 연결된 Tuya 센서를 읽어 메뉴의 서버정보 아래에 보여 줍니다(로그인한 모든 사용자에게, `.env`에 센서 정보가 있을 때). 읽지 못하면 `--`로 표시합니다. 화면을 보지 않아도 `logs/room.csv`에 날짜, 시각과 함께 저장합니다(읽지 못한 값은 빈칸). 읽기와 화면 갱신은 10초마다, 저장은 1분마다이며 `config.json`의 `room`에서 바꿉니다. `room.show`를 `false`로 하면 세 값의 표시를 한꺼번에 끕니다(저장과 접근 경보는 이어집니다).
- **접근 경보**: 센서가 움직임을 감지하면 `로그아웃` 아래에 감지한 시각과 함께 빨간 경보를 10초 동안 띄웁니다(소유자에게만). 화면을 보지 않아도 서버가 켜져 있는 동안에는 계속 감시하며, 감지할 때마다 `logs/alert.log`에 한 줄씩 기록합니다(`config.json`의 `room.alert_log`로 끌 수 있습니다). 주기 설정과 상관없이 언제나 1초마다 확인합니다.
- **소유자 전용 주소**: 서버 상태(`/api/health`, `/api/tools`, `/api/thermal`), 접근 경보(`/api/room/alert`)와 API 문서(`/api/docs`, `/api/redoc`)는 소유자만 열 수 있습니다.
- **추론 과정 보기**: 옵션에서 켜면 모델이 답하기 전에 생각한 과정을 한국어로 보여 줍니다. 가끔 영어가 섞일 수 있습니다.
- 실시간 답변, 마크다운과 수식 표시, 답변의 경과 시간과 예상 시간 표시

## 준비물

- Python 3.12 (이 버전에서 확인했습니다)
- [Ollama](https://ollama.com)와 **도구 호출(tools)을 지원하는 모델**
- PostgreSQL (선택). 없어도 실행되지만 대화 저장과 이전 대화 참조가 꺼집니다.
- [macmon](https://github.com/vladkens/macmon) (선택, `brew install macmon`). 없으면 온도, 팬 속도, 소비전력, 메모리가 표시되지 않습니다.
- mflux와 Z-Image Turbo 모델 (선택, Apple Silicon 맥). 그림을 그릴 때 씁니다. 없으면 그림 그리기만 꺼집니다.
- mlx-audio와 음성 모델 2개, 목소리 파일 (선택, Apple Silicon 맥). 음성으로 묻고 들을 때 씁니다. 없으면 마이크 버튼이 나오지 않습니다.
- Chrome 또는 Chromium (선택). 인포그래픽을 그릴 때 씁니다. 없으면 인포그래픽만 꺼집니다.

## 설치와 실행

아래는 macOS(Homebrew) 기준입니다.

```bash
git clone https://github.com/sang416/FastAPI-Server.git
cd FastAPI-Server

python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 대화 저장용 DB (선택). 테이블은 서버가 처음 켜질 때 만듭니다
brew install postgresql@17
brew services start postgresql@17
"$(brew --prefix postgresql@17)/bin/createdb" chatbot
```

[config.json](config.json)의 `ollama.model`을 쓸 모델로 바꾸고 내려받습니다. 기본값은 큰 모델(35B)이라 메모리가 많이 필요합니다. `num_ctx`(모델이 한 번에 보는 토큰 수)도 컴퓨터에 맞게 조절하세요. 모델은 마지막으로 쓴 뒤 `keep_alive_min`(기본 60분) 동안 메모리에 남아 다음 답변을 바로 시작합니다. 메모리가 모자라면 줄이세요.

```bash
ollama pull <모델 이름>

# 기본값(qwen4-ko:35b)을 그대로 쓸 때 : KO-Gate 를 받아 짧은 이름을 붙입니다
ollama pull hf.co/pbomaster/Qwen4-35B-A3B-KO-Gate-GGUF:Q4_K_M
ollama cp hf.co/pbomaster/Qwen4-35B-A3B-KO-Gate-GGUF:Q4_K_M qwen4-ko:35b
uvicorn agent_main:app --host 127.0.0.1 --port 8000
```

코드를 고쳐 가며 쓸 때는 대신 `python agent_main.py`로 실행하세요. 파일을 저장하면 저절로 다시 뜨며, 답변 중이어도 최대 10초만 기다립니다.

브라우저에서 <http://127.0.0.1:8000>을 엽니다. `.env`가 없으면 로그인 없이 바로 쓸 수 있습니다.

## 설정

| 파일 | 내용 |
|---|---|
| [config.json](config.json) | 모델, 컨텍스트 크기, 업로드 제한, DB 주소, 기본 프롬프트. 항목 설명은 파일 안의 `_설명`에 있습니다. |
| [mcp_servers.json](mcp_servers.json) | MCP 서버 목록, 화면 스위치, 서버별 프롬프트 |
| `.env` | 로그인 정보 같은 비밀 값. 직접 만들어야 하며 Git에는 올라가지 않습니다. |

설정을 바꾸면 서버를 다시 시작하세요. 환경변수 `MODEL`, `OLLAMA_URL`, `DATABASE_URL`은 `config.json`보다 우선합니다.

### 로그인 (`.env`)

```dotenv
# Google 로그인
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=

# 비밀번호 로그인
APP_PASSWORD=

# 선택
OWNER_EMAIL=
ALLOWED_EMAILS=
CONTACT_EMAIL=
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
OPENAI_BALANCE=
ANTHROPIC_BALANCE=
TUYA_DEVICE_ID=
TUYA_ADDRESS=
TUYA_LOCAL_KEY=
TUYA_VERSION=
```

| 항목 | 설명 |
|---|---|
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | 둘 다 있으면 Google 로그인이 켜집니다. |
| `APP_PASSWORD` | 비밀번호 로그인. Google 로그인과 함께 쓰면 서버 컴퓨터에서 직접 열 때만 쓸 수 있습니다. |
| `OWNER_EMAIL` | 이 Google 계정을 소유자로 봅니다. 로그인 없이, 또는 비밀번호로 쓴 대화와 노트가 이 계정에 이어집니다. |
| `ALLOWED_EMAILS` | 쉼표로 구분한 이메일 목록. 있으면 이 사람들과 소유자만 쓸 수 있고, **비워 두면 Google 계정이 있는 누구나** 쓸 수 있습니다. |
| `CONTACT_EMAIL` | 소개, 개인정보처리방침, 약관 페이지에 표시할 문의 주소 |
| `OPENAI_API_KEY` | OpenAI API 키. 있으면 소유자가 외부 모델 Terra를 고를 수 있습니다. |
| `ANTHROPIC_API_KEY` | Claude API 키. 있으면 소유자가 외부 모델 Claude를 고를 수 있습니다. |
| `OPENAI_BALANCE`, `ANTHROPIC_BALANCE` | 결제 화면에서 본 계정 잔액(달러)과 그 시각. 예: `7.5 2026-01-31 19:00`. 모델 메뉴의 남은 크레딧에 씁니다. |
| `TUYA_DEVICE_ID`, `TUYA_ADDRESS`, `TUYA_LOCAL_KEY`, `TUYA_VERSION` | 방 센서의 기기 ID, 공유기 안의 IP 주소, 로컬 키, 프로토콜 버전(비우면 3.5). 움직임을 1번(`pir`), 온도를 7번(°C × 10), 습도를 8번(%), 조도를 11번(Lux)에 싣는 센서에서 확인했습니다. |

Google 로그인을 쓰려면 [Google Cloud Console](https://console.cloud.google.com/apis/credentials)에서 "웹 애플리케이션" OAuth 클라이언트를 만들고, 승인된 리디렉션 URI에 쓸 주소를 등록합니다.

```
http://localhost:8000/auth/google/callback
https://<내 도메인>/auth/google/callback
```

컴퓨터에서 Google 로그인을 시험할 때는 `127.0.0.1`이 아니라 등록한 주소와 같은 `http://localhost:8000`으로 여세요.

## 인터넷에 공개하기

[Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/)로 `http://127.0.0.1:8000`을 연결하는 방식을 기준으로 만들었습니다. 공개하기 전에 확인하세요.

- **로그인을 먼저 설정하세요.** 로그인 설정이 없을 때 외부 접속을 막는 기능은 Cloudflare Tunnel을 거친 요청에만 동작합니다. 포트포워딩이나 다른 프록시로 열면 누구나 들어올 수 있습니다.
- **사용량 제한이 없습니다.** 로그인한 사람은 질문을 몇 번이든 보낼 수 있으므로, 아는 사람끼리 쓸 때는 `ALLOWED_EMAILS`를 채우세요.
- **공개 페이지를 자기 것으로 바꾸세요.** [static/public/](static/public/)의 소개, 개인정보처리방침, 약관과 `head.html`의 Google 사이트 확인 태그, `logo.png`는 이 프로젝트 운영자의 것입니다.

## 데이터가 있는 곳

답변은 내 컴퓨터의 모델이 만들며, 이용자의 대화를 외부 AI 회사로 보내지 않습니다. 소유자가 모델 메뉴에서 외부 모델을 직접 고른 대화(원격 제어에서 읽은 파일 포함)만 그 모델의 회사(OpenAI 또는 Anthropic)로 갑니다. 다만 인터넷과 완전히 분리된 것은 아닙니다.

- 대화는 PostgreSQL에, 노트와 첨부 문서는 `notes/`와 `uploads/`에 저장됩니다.
- 웹 검색을 켜면 모델이 만든 검색어가 외부 검색 엔진으로 전송되고, 앞쪽 검색 결과의 웹 페이지(검색 한 번에 최대 5개)에 자동으로 접속합니다.
- 화면의 본문 글꼴과, 챗봇이 만든 HTML 파일의 수식은 jsDelivr에서 내려받습니다. 마크다운, 수식, 코드 색칠 라이브러리는 [static/vendor/](static/vendor/)에 받아 둔 것을 쓰며, 채팅 화면은 다른 사이트의 스크립트를 실행하지 않습니다(버전 올리기: `chatbot/vendor.py`).

### 접속 기록

요청마다 아래 한 줄이 터미널에 표시되고 `logs/access.log`에 저장됩니다. 파일은 날마다 나뉘며 90일이 지나면 지워집니다.

```
시각 | 로그인/접속 | IP | 위치 | Google 아이디 | 방식 경로 → 결과
```

위치는 Cloudflare가 붙여 주는 값입니다. 국가만 나오면 Cloudflare 대시보드의 Rules → Transform Rules → Managed Transforms에서 "Add visitor location headers"를 켜면 도시까지 나옵니다.

## 동작 방식

```
브라우저 ──▶ FastAPI ──▶ Ollama : 질문 + 쓸 수 있는 도구 목록
                │           │
                │           ├─ 도구 요청 ──▶ MCP 서버 실행 ──▶ 결과를 붙여 다시 질문
                │           └─ 답변 ──▶ 거짓말 검사 ──▶ (선택) 점검 ──▶ 고칠 점이 있으면 한 번 다시 쓰기
                ├──▶ PostgreSQL : 질문과 답변 저장
브라우저 ◀── 답변 조각을 만들어지는 대로 전송 (NDJSON)
```

### 기본 도구

| 서버 | 하는 일 |
|---|---|
| `notes` | 현재 시각, 노트 목록 보기와 읽기, 저장 |
| `lunar` | 양력과 한국 음력 변환 |
| `calc` | 파이썬 코드로 계산. 표준 라이브러리만 쓰며 한 번에 10초, 메모리 512MB까지. macOS의 `sandbox-exec`로 격리하고, 이것이 없으면 이 도구만 꺼집니다 |
| `docs` | 첨부한 문서 읽기 |
| `files` | 답변 내용을 HTML 파일로 만들어 내려받기. 본문의 출처 번호 `[1]`을 누르면 그 웹페이지가 새 탭에서 열립니다 |
| `infographic` | 내용을 PNG 인포그래픽으로 그려 내려받기 (Chrome 필요. 이미지 생성 모델이 아니라 코드로 그립니다) |
| `paint` | 이미지 생성 모델로 그림을 그려 내려받기 (소유자 전용. mflux 필요. 아래 '그림 그리기 준비') |
| `web` | 웹 검색과 웹 페이지 읽기(한 답변에 각각 최대 10번). 내부망 주소는 막습니다 |
| `history` | 이전 대화 검색 (PostgreSQL 필요) |
| `bible` | 성경(개역한글) 검색과 장절 읽기 (PostgreSQL, pgvector, 임베딩 모델 필요. 아래 '성경 검색 준비') |

### 그림 그리기 준비

mflux는 챗봇과 다른 가상환경에 설치합니다. 모델은 약 5.5GB이고, 그리는 동안 메모리를 6GB쯤 씁니다. 글자가 들어가는 그림에 쓰는 Ideogram 4.6은 약 11GB이고 메모리를 12GB쯤 씁니다. 이 모델은 비상업용 라이선스입니다. 받지 않으면 글자가 있는 그림도 Z-Image Turbo로 그립니다.

```bash
python3.12 -m venv ~/mflux/venv
~/mflux/venv/bin/pip install mflux
HF_HOME=~/mflux/hf ~/mflux/venv/bin/hf download filipstrand/Z-Image-Turbo-mflux-4bit
~/mflux/venv/bin/hf download OsaurusAI/Ideogram-4.6-dev-mflux-4bit --local-dir ~/mflux/ideogram-4.6-dev-mflux-4bit   # 선택
```

`config.json`의 `tools.paint`에서 `command`를 `mflux-generate-z-image-turbo`의 전체 경로로, `model_dir`을 위의 `hf` 폴더의 전체 경로로 바꿉니다. Ideogram을 받았으면 `text_command`를 `mflux-generate-ideogram4.6`의 전체 경로로, `text_model`을 받은 폴더의 전체 경로로 바꿉니다. 그런 다음 서버를 다시 켭니다. 끄려면 `mcp_servers.json`의 `paint`에 `"enabled": false`를 넣습니다.

### 음성 준비

챗봇과 같은 가상환경에 설치합니다. 모델은 모두 7GB쯤이고, 쓰는 동안 메모리를 7GB쯤 차지합니다. 5분 동안 안 쓰면 돌려줍니다.

```bash
pip install mlx-audio
hf download mlx-community/Qwen3-ASR-1.7B-bf16                    # 받아쓰기
hf download mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit          # 읽기
```

프로젝트 폴더에 흉내 낼 목소리(3~10초 WAV)와 그 소리에서 말한 글을 적은 파일을 두고, `config.json`의 `voice`에서 `ref_audio`와 `ref_text`에 이름을 적습니다. **글은 소리와 똑같아야 합니다.** 다르면 엉뚱한 말이 섞입니다. 목소리 파일은 Git에 올라가지 않습니다(`.gitignore`). 자기 목소리이거나 허락받은 목소리만 쓰세요. 실제 사람의 목소리라면 `open_to_all`을 `false`로 두세요. `true`면 다른 사용자가 아무 글이나 그 목소리로 읽힐 수 있습니다.

지명이나 이름처럼 자주 말하는데 잘못 받아쓰는 낱말은 `voice`의 `words`에 적어 두면 더 잘 알아듣습니다. 메모리가 모자라면 `stt_model`을 `mlx-community/whisper-large-v3-turbo-asr-fp16`, `stt_language`를 `ko`로 바꾸세요. 조금 덜 정확하지만 메모리를 2.5GB 덜 씁니다. 바꾼 값은 서버를 다시 켜면 적용됩니다.

음성 기능을 끄려면 `voice`의 `enabled`를 `false`로 합니다.

### 성경 검색 준비

본문은 `chatbot` DB의 `bible_verses` 표에 넣고, 뜻으로 찾기 위해 구절마다 임베딩(벡터)을 만들어 둡니다. 한 번만 하면 됩니다.

```bash
# 1) PostgreSQL 확장 pgvector. Homebrew 의 pgvector 는 PostgreSQL 18 · 19 용이라 17 에서는 소스로 빌드합니다
git clone --depth 1 --branch v1.0.0 https://github.com/pgvector/pgvector.git
cd pgvector && make PG_CONFIG="$(brew --prefix postgresql@17)/bin/pg_config" install && cd ..

# 2) 임베딩 모델
ollama pull qwen3-embedding:4b

# 3) 본문 넣기 + 임베딩 만들기 (31,103절, Apple M5 Pro 에서 약 33분. 멈춰도 다시 돌리면 이어서 합니다)
python -m mcp_servers.bible_load
```

본문은 [thiagobodruk/bible](https://github.com/thiagobodruk/bible)(MIT)의 `ko_krv.json`을 받습니다. 개역한글판은 2012년에 저작권이 끝났습니다. 설정은 [config.json](config.json)의 `tools.bible`에 있고, 임베딩 모델을 바꾸면 `python -m mcp_servers.bible_load --reembed`로 다시 만듭니다.

`/bible 원수를 사랑하라는 말씀`처럼 물으면 모델을 부르기 전에 서버가 성경부터 찾아 결과를 붙여 보냅니다. `/bible` 없이 물어도 모델이 필요하다고 보면 성경 검색 도구를 씁니다.

### 도구 추가하기

[mcp_servers.json](mcp_servers.json)의 `servers`에 항목을 넣고 서버를 다시 시작하면 됩니다. 코드는 고치지 않아도 됩니다.

```json
"my_tool": {
  "command": "{python}",
  "args": ["-m", "mcp_servers.my_tool"],
  "prompt": ["이런 질문에는 {tool:도구_이름} 을 쓰세요."],
  "switch": { "label": "내 도구", "default": true }
}
```

`switch`를 넣으면 화면에 켜기/끄기 스위치가 생깁니다. `switch`에 `command`를 넣으면 채팅창에서 그 명령어로도 켜고 끕니다. 새 서버를 만들 때는 [mcp_servers/lunar.py](mcp_servers/lunar.py)를 참고하세요.

## 폴더 구조

```
agent_main.py      앱 조립, 웹 주소(API)
chatbot/           답변 순서, 모델 호출, 로그인, DB 저장 등
mcp_servers/       기본 MCP 도구 서버
static/            챗봇 화면 (index.html, style.css, js/)
static/public/     로그인 없이 보는 페이지와 공통 테마
static/vendor/     화면이 쓰는 외부 라이브러리 (chatbot/vendor.py 가 받는다)
backups/           원격 제어로 고치기 전의 파일 (자동으로 생기며 Git에는 올라가지 않음)
logs/              접속 기록 · 접근 경보 · 방 온도/습도/조도 기록 (자동으로 생기며 Git에는 올라가지 않음)
tests/             자동 테스트
evals/             답변 채점 (대표 질문과 채점 프로그램)
config.py          설정 파일을 읽고 검사
```

어떤 기능을 고칠 때 어느 파일을 볼지는 [chatbot/\_\_init\_\_.py](chatbot/__init__.py)에, API와 이벤트 형식은 [agent_main.py](agent_main.py) 맨 위에 정리되어 있습니다.

## 테스트

```bash
python -m unittest
```

Ollama, PostgreSQL, Google 계정 없이 실행됩니다.

## 답변 채점

테스트는 고장 났는지를 보고, 채점은 답이 좋아졌는지를 봅니다. 대표 질문 52개를 실제로 물어 정확도(50), 속도(25), 다양성(15), 그림(10)을 매깁니다.

```bash
python -m evals run 고치기전            # 묻고 채점까지. --core 를 붙이면 14개만
python -m evals run 고친뒤
python -m evals compare 고치기전 고친뒤   # 나아졌는지 판단
```

채점은 다른 로컬 모델이 맡으며 외부로 보내는 것은 웹 검색뿐입니다. 사용자들의 대화는 읽지 않습니다. 같은 Ollama를 쓰므로 도는 동안 챗봇이 느려집니다. 질문은 [evals/questions.json](evals/questions.json)에, 점수의 뜻과 나머지 명령은 [evals/\_\_init\_\_.py](evals/__init__.py)에 있습니다.
