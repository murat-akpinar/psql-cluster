"""python3 image/test_cluster.py"""
import copy

from cluster import DAY, backup_is_fresh, due, problems

OK = {"members": [
    {"name": "node1", "role": "leader", "state": "running"},
    {"name": "node2", "role": "sync_standby", "state": "streaming", "lag": 0},
    {"name": "node3", "role": "replica", "state": "streaming", "lag": 0},
]}


def broken(index, **change):
    cluster = copy.deepcopy(OK)
    cluster["members"][index].update(change)
    return problems(cluster)


def backup(kind, age_days, error=False):
    return {"type": kind, "timestamp": {"stop": NOW - age_days * DAY}, "error": error}


NOW = 100 * DAY
assert problems(OK) == []
assert problems({"members": OK["members"][:2]})
assert problems({**OK, "pause": True})
assert broken(0, role="replica")
assert broken(1, role="replica")
assert broken(2, state="stopped")
assert broken(2, lag="unknown")
assert broken(2, lag=10**9)

assert due([], NOW) == "full"
assert due([{"status": {"code": 1}}], NOW) == "full"
assert due([{"backup": [backup("full", 0.5)]}], NOW) is None
assert due([{"backup": [backup("full", 2)]}], NOW) == "diff"
assert due([{"backup": [backup("full", 2), backup("diff", 0.5)]}], NOW) is None
assert due([{"backup": [backup("full", 8), backup("diff", 0.5)]}], NOW) == "full"

assert not backup_is_fresh([], NOW)
assert backup_is_fresh([{"backup": [backup("full", 1)]}], NOW)
assert not backup_is_fresh([{"backup": [backup("full", 2)]}], NOW)
assert not backup_is_fresh([{"backup": [backup("full", 1, error=True)]}], NOW)
print("ok")
