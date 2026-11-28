import os
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


def environment() -> dict:
    """저장소 루트의 .env와 환경변수를 합친다. 환경변수에 지정한 값이 우선한다."""
    values = dotenv_values(ROOT / ".env", encoding="utf-8-sig", interpolate=False)
    return {key: value for key, value in values.items() if value is not None} | dict(os.environ)


def seconds(env, name, default):
    """밀리초로 적은 설정값을 초로 읽는다."""
    raw = env.get(name)
    try:
        return float(raw) / 1000 if raw not in (None, "") else default
    except ValueError:
        return default
