from applywell.startup import settings_or_exit
from applywell.worker.factory import create_celery
from applywell.worker.process import connect_process_signals
from applywell.worker.runtime import WorkerRuntime

settings = settings_or_exit()
app = create_celery(settings)
connect_process_signals(settings, WorkerRuntime)
