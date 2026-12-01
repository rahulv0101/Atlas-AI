"""Keep the first OS boot-clock query off the compact UI request thread."""
import threading
from atlas_ai.startup_verification import boot_clock


class ClockWarmup:
    def __init__(self,clock=boot_clock):
        self.clock=clock;self.ready=threading.Event();self.lock=threading.Lock();self.started=False

    def _run(self):
        try:self.clock();self.ready.set()
        except Exception:
            with self.lock:self.started=False

    def observe(self,storage,verify):
        if not self.ready.is_set():
            with self.lock:
                if not self.started:
                    self.started=True
                    threading.Thread(target=self._run,name='startup-clock-observation',daemon=True).start()
            if not self.ready.is_set():return {'state':'startup_clock_warming','verified':False}
        return verify(storage)


warmup=ClockWarmup()
