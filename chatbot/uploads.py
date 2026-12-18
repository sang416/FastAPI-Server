"""uploads/ 의 사용자 폴더에 파일 저장 : 화면 첨부(/api/upload)와 도구 결과의 파일이 함께 쓴다."""

import re
from datetime import datetime
from pathlib import Path

from config import CONFIG, user_folder

UPLOAD = CONFIG.upload


def upload_file_name(original: str, ext: str) -> str:
    """'20261206-193339_원래이름.pdf' 형태의 저장 이름.
    글자 · 숫자 · . - _ 외의 문자는 _ 로 바꿔 경로 탈출(../)과 이상한 문자를 막고,
    앞에 시각을 붙여 같은 이름끼리 덮어쓰지 않게 한다."""
    stem = re.sub(r"[^\w.-]+", "_", Path(original).stem).strip("._")[:60] or "file"
    return f"{datetime.now():%Y%m%d-%H%M%S}_{stem}{ext}"


def save_upload(user_id: str, data: bytes, original: str, ext: str) -> dict:
    """사용자의 첨부 폴더에 파일을 저장하고 {name: 저장 이름, original, size} 를 돌려준다.
    화면 첨부(/api/upload)와 도구 결과의 파일이 함께 쓴다."""
    saved = upload_file_name(original, ext)
    (user_folder(UPLOAD.path, user_id) / saved).write_bytes(data)
    return {"name": saved, "original": original, "size": len(data)}
