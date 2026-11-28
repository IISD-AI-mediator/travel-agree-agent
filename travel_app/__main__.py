import socket

from . import create_app
from .config import environment


def lan_addresses():
    try:
        found = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        return []
    return [address for address in found if not address.startswith("127.")]


if __name__ == "__main__":
    env = environment()
    app = create_app()
    host, port = env.get("HOST") or "0.0.0.0", int(env.get("PORT") or "8000")
    setup = app.extensions["travel_actions"].setup_status()
    print("여행 의견 조율 Agent")
    print(f"  내 컴퓨터:    http://localhost:{port}")
    for address in lan_addresses() if host in ("0.0.0.0", "::") else []:
        print(f"  같은 와이파이: http://{address}:{port}")
    print(f'  AI:           {setup["aiText"]}')
    print(f'  장소 데이터:  {setup["placesText"]}')
    print(f'  숙박 요금:    {setup["hotelsText"]}')
    if not setup["ready"]:
        print("  ※ 키가 없으면 방을 만들 수 없어요. .env.example을 참고해 .env를 채운 뒤 다시 시작해 주세요.")
    print(flush=True, end="")
    try:
        from waitress import serve
    except ModuleNotFoundError:
        from werkzeug.serving import run_simple

        serving = lambda: run_simple(host, port, app, threaded=True, use_reloader=False)
    else:
        serving = lambda: serve(app, host=host, port=port, threads=int(env.get("THREADS") or "8"))
    try:
        serving()
    finally:
        app.extensions["travel_runner"].close()  # 하던 일은 방에 저장되어 있어, 다시 켜면 그 단계부터 이어 간다
