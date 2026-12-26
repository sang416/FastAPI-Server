"""uploads/ 의 사용자 폴더에 파일 저장 : 화면 첨부(/api/upload)와 도구 결과의 파일이 함께 쓴다."""

import re
from datetime import datetime
from itertools import count
from pathlib import Path

from config import CONFIG, user_folder

UPLOAD = CONFIG.upload


def upload_file_name(original: str, ext: str) -> str:
    """'20261206-193339_원래이름.pdf' 형태의 저장 이름을 만든다.

    글자 · 숫자 · . - _ 외의 문자는 _ 로 바꿔 경로 탈출(../)과 이상한 문자를 막고,
    앞에 시각을 붙인다. 같은 초에 만든 같은 이름은 save_new 가 나눈다.
    """
    stem = re.sub(r"[^\w.-]+", "_", Path(original).stem).strip("._")[:60] or "file"
    return f"{datetime.now():%Y%m%d-%H%M%S}_{stem}{ext}"


def save_new(folder: Path, original: str, ext: str, data: bytes) -> str:
    """새 파일로 저장한다 (덮어쓰지 않는다).

    Args:
        folder: 저장할 폴더.
        original: 원래 파일 이름.
        ext: 확장자.
        data: 파일 내용.

    Returns:
        저장 이름. 이미 있는 이름이면 뒤에 -2, -3 … 을 붙인다.
    """
    first = upload_file_name(original, ext)
    for n in count(1):
        name = first if n == 1 else f"{first.removesuffix(ext)}-{n}{ext}"
        try:
            with open(folder / name, "xb") as f:           # x : 이미 있으면 오류
                f.write(data)
            return name
        except FileExistsError:
            continue


def save_upload(user_id: str, data: bytes, original: str, ext: str) -> dict:
    """사용자의 첨부 폴더에 파일을 저장한다.

    화면 첨부(/api/upload)와 도구 결과의 파일이 함께 쓴다.

    Args:
        user_id: 사용자 id.
        data: 파일 내용.
        original: 원래 파일 이름.
        ext: 확장자.

    Returns:
        {name: 저장 이름, original: 원래 이름, size: 크기}.
    """
    saved = save_new(user_folder(UPLOAD.path, user_id), original, ext, data)
    return {"name": saved, "original": original, "size": len(data)}
