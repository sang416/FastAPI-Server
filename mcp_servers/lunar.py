"""MCP 서버 'lunar' : 양력 ↔ 음력 변환 (한국 음력).

도구
  solar_to_lunar(year, month, day)              양력 → 음력 날짜 · 윤달 여부 · 간지
  lunar_to_solar(year, month, day, leap_month)  음력 (윤달이면 leap_month=true) → 양력 날짜 · 요일 · 간지

인자를 날짜 글자 하나('2027-01-01')가 아니라 연 · 월 · 일 숫자로 받는다.
작은 모델이 글자로 받으면 연도를 빼먹는 일('1월 1일')이 잦아서, 연도를 필수 칸으로 만들었다.

계산은 korean-lunar-calendar 패키지가 한다 (한국천문연구원 KASI 데이터 기준).
  - 중국 음력과 날짜가 하루 다를 때가 있다 (기준 시간대가 달라서). 이 서버는 한국 음력을 따른다.
  - 쓸 수 있는 범위 : 양력 1000-02-13 ~ 2050-12-31, 음력 1000-01-01 ~ 2050-11-18
"""

from datetime import date

from korean_lunar_calendar import KoreanLunarCalendar
from mcp.server.mcpserver import MCPServer

from mcp_servers.common import ToolError

mcp = MCPServer("lunar")

WEEKDAYS = "월화수목금토일"
SOLAR_RANGE = "양력 1000-02-13 ~ 2050-12-31"
LUNAR_RANGE = "음력 1000-01-01 ~ 2050-11-18"


def solar_text(y: int, m: int, d: int) -> str:
    """양력 날짜와 요일을 적는다. 예) '2026-12-07 (월요일)'."""
    return f"{y:04d}-{m:02d}-{d:02d} ({WEEKDAYS[date(y, m, d).weekday()]}요일)"


def lunar_text(cal: KoreanLunarCalendar) -> str:
    """cal 에 설정된 음력 날짜를 적는다.

    예) '2025-윤06-01' 대신 읽기 쉬운 '2025년 윤6월 1일'
    """
    leap = "윤" if cal.isIntercalation else ""
    return f"{cal.lunarYear}년 {leap}{cal.lunarMonth}월 {cal.lunarDay}일"


def to_lunar(y: int, m: int, d: int) -> KoreanLunarCalendar | None:
    """양력을 음력으로 바꾼다. 범위 밖이면 None."""
    cal = KoreanLunarCalendar()
    return cal if cal.setSolarDate(y, m, d) else None


@mcp.tool()
def solar_to_lunar(year: int, month: int, day: int) -> str:
    """양력 날짜를 한국 음력으로 바꾼다.

    예: 양력 2026년 12월 7일 → year=2026, month=12, day=7.
    결과에 음력 날짜, 윤달 여부, 간지(예: 병오년 기해월 을묘일)가 들어 있다.

    Args:
        year: 양력 연도.
        month: 양력 월.
        day: 양력 일.
    """
    y, m, d = year, month, day
    try:
        date(y, m, d)                                    # 2월 30일 같은 없는 날짜를 거른다
    except ValueError:
        raise ToolError(f"양력 {y}년 {m}월 {d}일은 없는 날짜입니다.")
    cal = to_lunar(y, m, d)
    if cal is None:
        raise ToolError(f"변환할 수 있는 범위는 {SOLAR_RANGE} 입니다.")
    return "\n".join([
        f"양력 {solar_text(y, m, d)}",
        f"음력 {lunar_text(cal)}" + (" (윤달)" if cal.isIntercalation else ""),
        f"간지 {cal.getGapJaString()} ({cal.getChineseGapJaString()})",
    ])


@mcp.tool()
def lunar_to_solar(year: int, month: int, day: int, leap_month: bool = False) -> str:
    """한국 음력 날짜를 양력으로 바꾼다.

    예: 음력 2027년 1월 1일(설날) → year=2027, month=1, day=1.

    Args:
        year: 음력 연도. 반드시 넣는다 ('올해' · '내년'이면 지금 연도에서 계산한 숫자).
        month: 음력 월.
        day: 음력 일.
        leap_month: 윤달의 날짜면 true 로 준다 (예: 2025년 윤6월 1일 → year=2025, month=6, day=1, leap_month=true).
    """
    y, m, d = year, month, day
    if not (1 <= m <= 12 and 1 <= d <= 30):
        raise ToolError(f"음력 {y}년 {m}월 {d}일은 없는 날짜입니다 (월 1~12, 일 1~30).")

    cal = KoreanLunarCalendar()
    if not cal.setLunarDate(y, m, d, leap_month):
        if not (1000, 1, 1) <= (y, m, d) <= (2050, 11, 18):
            raise ToolError(f"변환할 수 있는 범위는 {LUNAR_RANGE} 입니다.")
        if leap_month and not cal.setLunarDate(y, m, 1, True):
            raise ToolError(f"음력 {y}년에는 윤{m}월이 없습니다.")
        raise ToolError(f"음력 {y}년 {'윤' if leap_month else ''}{m}월은 29일까지라 {d}일이 없습니다.")
    sy, sm, sd = cal.solarYear, cal.solarMonth, cal.solarDay

    # 작은달(29일)의 30일처럼 없는 날짜도 패키지는 다음 달 1일로 넘겨 버린다 → 되돌려 보고 같은지 확인
    back = to_lunar(sy, sm, sd)
    if back is None or (back.lunarMonth, back.lunarDay, back.isIntercalation) != (m, d, leap_month):
        raise ToolError(f"음력 {y}년 {'윤' if leap_month else ''}{m}월은 29일까지라 {d}일이 없습니다.")

    lines = [f"음력 {lunar_text(back)}", f"양력 {solar_text(sy, sm, sd)}",
             f"간지 {back.getGapJaString()} ({back.getChineseGapJaString()})"]

    # 같은 달에 윤달이 있으면 알려 준다 (생일 · 제사처럼 '윤달이냐 아니냐'가 중요한 경우)
    if not leap_month:
        other = KoreanLunarCalendar()
        if other.setLunarDate(y, m, d, True):
            other_back = to_lunar(other.solarYear, other.solarMonth, other.solarDay)
            if other_back and other_back.isIntercalation and other_back.lunarDay == d:
                lines.append(f"참고: 이 해에는 윤{m}월도 있습니다. 윤{m}월 {d}일은 양력 "
                             f"{solar_text(other.solarYear, other.solarMonth, other.solarDay)}")
    return "\n".join(lines)


if __name__ == "__main__":
    mcp.run()   # 기본값 transport="stdio"
