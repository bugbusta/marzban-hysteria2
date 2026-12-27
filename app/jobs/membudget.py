from app import scheduler
from app.utils import membudget


def memory_guard():
    membudget.tick()


scheduler.add_job(memory_guard, "interval", seconds=30, coalesce=True, max_instances=1, misfire_grace_time=30)
