import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from langgraph.errors import GraphRecursionError


class Runner:
    """The persisted due index remains authoritative across restarts and workers."""

    def __init__(self, store, graph, *, workers=4):
        self.store, self.graph, self.workers = store, graph, workers
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, name="travel-scheduler", daemon=True)

    def run(self):
        active = {}
        with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="travel-room") as pool:
            while not self.stop.is_set():
                pause = 0.6
                try:
                    for room_id, future in list(active.items()):
                        if future.done():
                            del active[room_id]
                            future.result()
                    for room_id in self.store.due():
                        if len(active) >= self.workers:
                            break
                        if room_id not in active:
                            active[room_id] = pool.submit(self.advance, room_id)
                            active[room_id].add_done_callback(lambda _: self.wake.set())
                    # 발언 간격처럼 곧 돌아올 일이 있으면 그때 맞춰 깬다
                    soonest = self.store.soonest()
                    if soonest is not None:
                        pause = min(pause, max(0.005, soonest - time.time()))
                except Exception:
                    logging.getLogger(__name__).exception("Travel scheduler iteration failed")
                self.wake.wait(pause)
                self.wake.clear()

    def advance(self, room_id):
        try:
            self.graph.invoke({"room": room_id}, {"recursion_limit": 240})
        except GraphRecursionError:
            pass  # 남은 일은 저장된 단계에서 다음 차례에 이어 간다

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.thread.is_alive():
            self.thread.join(15)
