from sqlalchemy import Delete, delete

from applywell.db.base import Base


def delete_backlog(model: type[Base]) -> Delete:
    # The default reads every removed id back, which exhausts the worker's memory on a backlog.
    return delete(model).execution_options(synchronize_session=False)
