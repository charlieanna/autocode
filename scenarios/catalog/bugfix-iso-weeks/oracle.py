from harness.oracle import python_change_checks


def check(project, scenario, run=None):
    return python_change_checks(project, scenario, package="timesheet", run=run)
