"""Background worker: saves Write-Behind changes every few seconds."""
import logging
import threading

log = logging.getLogger(__name__)


class WriteBehindWorker:
    def __init__(self, service, interval):
        self.service = service
        self.interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def _run(self):
        # wait() returns True only when stop() is called
        while not self._stop.wait(self.interval):
            self._safe_flush()

    def _safe_flush(self):
        try:
            self.service.flush()
        except Exception:                      # never let the worker die
            log.exception("Saving failed; will try again")

    def stop(self):
        """Stop the thread and save anything still waiting."""
        if self._stop.is_set():
            return
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)
        self._safe_flush()
