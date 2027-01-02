"""챗봇 서버의 부품들. agent_main.py(웹 주소)가 이것들을 조립한다.

질문 하나가 지나가는 순서
  agent_main.py → stream.py (화면으로 흘려보내기)
                → agent.py → prompts.py (시스템 프롬프트)
                           → tokens.py  (컨텍스트에 맞게 줄이기)
                           → ollama.py  (모델 호출)
                           → mcp_hub.py → tool_result.py (도구 실행 → 결과 변환)
                           → review.py  (답변 점검 : 켰을 때, 또는 틀리기 쉬운 답일 때)
                           → database.py (저장)

고치고 싶은 것          볼 파일
─────────────────────  ──────────────────────────────────
답변하는 순서 · 규칙     agent.py
화면으로 가는 스트림     stream.py
끊겨도 답변 이어 만들기   jobs.py
모델 호출 · 오류 · 시간   ollama.py
고를 수 있는 모델        models.py (화면은 static/js/models.js)
외부 모델 · 한 달 한도   external.py · claude.py (집 모델로 바꾸는 일은 agent.py 의 use_home, 설정은 config.json 의 external)
도구 켜기/끄기 · 실행    mcp_hub.py
도구의 이미지 · 파일     tool_result.py · uploads.py
대화가 길 때 줄이는 법   tokens.py
모델에게 주는 안내       prompts.py (글 자체는 config.json · mcp_servers.json)
답변 점검               review.py
파이썬 계산 도구         mcp_servers/calc.py (언제 쓸지는 mcp_servers.json, 한 답변에 몇 번까지는 config.json 의 tool_limits)
웹 출처 번호 · 목록      sources.py (본문의 번호를 링크로 만드는 것은 static/js/markdown.js)
'/bible' 질문           agent.py (검색은 mcp_servers/bible.py, 본문 넣기는 mcp_servers/bible_load.py)
'/info' 인포그래픽       agent.py (그리기는 mcp_servers/infographic.py, 내용 검사는 infographic_spec.py, 모양은 infographic_draw.py · infographic_plot.py)
그림 그리기             agent.py 의 talks_about_pictures (그리기 · 검사는 mcp_servers/paint.py)
옵션 명령어 ('/web off')  static/js/switches.js (이름은 mcp_servers.json 의 switch.command)
내 컴퓨터 파일 보기 · 고치기  remote.py ('/file' · '/remote'), local_files.py (막는 곳 · 저장), static/js/local.js
음성으로 묻고 듣기       voice.py (모델은 voice_worker.py, 읽을 글로 바꾸기는 speech_text.py, 화면은 static/js/voice.js)
섞인 중국어 고치기       foreign.py
틀린 수식 고치기         latex.py (KaTeX 가 아는 명령 목록은 katex_commands.txt)
대화 저장 · 이전 대화    database.py
대화이력 · 공유 링크     history.py (화면은 static/js/history.js · history_menu.js · share.js)
답변 예상 시간          timing.py
로그인 · 사용자 구분     auth.py · google_login.py
접속 기록               access_log.py
컴퓨터 온도 표시         thermal.py (화면은 static/js/thermal.js)
방 온도 · 습도 표시       room.py · room_worker.py (화면은 static/js/room.js, 센서 번호는 .env 의 SWITCHBOT_DEVICE_ID)
소개 · 개인정보 · 약관   public_pages.py (글은 static/public/)
화면의 외부 라이브러리    vendor.py (받아서 static/vendor/ 에 두는 도구), 보안 정책은 agent_main.py 의 CHAT_POLICY
"""
