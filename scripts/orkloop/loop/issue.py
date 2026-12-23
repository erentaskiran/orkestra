"""The stored text of the GitHub issue a task was made from."""


def run_of(c, job, n):
    """The issue_runs row of the task, or None."""
    return c.execute("SELECT * FROM issue_runs WHERE job=? AND n=?", (job, n)).fetchone()
