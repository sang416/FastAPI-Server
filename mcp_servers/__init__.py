"""
MCP 도구 서버 모음  (mcp 2.x / MCPServer)
=========================================

chatbot/mcp_hub.py 가 mcp_servers.json 에 적힌 대로 각 서버를 '자식 프로세스'로 띄우고
stdio(표준 입출력)로 대화한다.  실행 위치(cwd)가 프로젝트 폴더라서
`python -m mcp_servers.docs` 처럼 모듈로 실행되고, 프로젝트의 config.py 를 import 할 수 있다.

  서버      파일          도구 (모델에게 보이는 이름)
  ───────  ────────────  ─────────────────────────────────────────────────────
  notes    notes.py      notes__now · notes__list_notes · notes__read_note · notes__save_note
  lunar    lunar.py      lunar__solar_to_lunar · lunar__lunar_to_solar   (양력 ↔ 한국 음력)
  docs     docs.py       docs__list_uploads · docs__read_document
  web      web.py        web__search                     (화면 스위치로 켜고 끔)
  history  history.py    history__search                 (DB 에 연결돼 있으면 늘 켜짐)
  (공통)   common.py     경로 안전장치 · 시각 · 로그 정리

공통 규칙
  - 오류는 ToolError 로 던진다 → 모델이 오류 글을 읽고 다른 방법을 시도할 수 있다
  - 설정값은 config.json (config.CONFIG.tools.*) 에서 읽는다
  - 단독 실행으로 시험해 볼 수 있다 : python -m mcp_servers.notes  (stdin 으로 MCP 메시지를 기다림)
"""
