"""로그 : 모든 줄 앞에 시각을 붙인다."""

import logging
import time
from typing import Any

# 로그 앞에 시각을 붙인다 :  "2026-12-12 14:03:05 INFO:     112.158.x.x:0 - "POST /api/chat ..." 200 OK"
LOG_TIME_FMT = "%Y-%m-%d %H:%M:%S"


def log(*args: object, **kwargs: Any) -> None:
    """시각을 앞에 붙여 print 한다 (uvicorn 로그와 같은 모양)."""
    print(time.strftime(LOG_TIME_FMT), *args, **kwargs)


def add_time_to_uvicorn_logs() -> None:
    """uvicorn 이 이미 달아 둔 로그 형식 앞에 시각(%(asctime)s)을 붙인다.

    uvicorn 은 이 파일을 불러오기 전에 로그 설정을 마치므로, 여기서 바꿔도 그대로 적용된다 (--reload 포함).
    """
    for name in ("uvicorn", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            old = handler.formatter
            if old is None or "%(asctime)s" in old._fmt:
                continue
            handler.setFormatter(type(old)(fmt="%(asctime)s " + old._fmt, datefmt=LOG_TIME_FMT,
                                           use_colors=getattr(old, "use_colors", None)))
