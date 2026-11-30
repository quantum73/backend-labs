from checkout_app.application.errors import ApplicationError
from checkout_app.domain.errors import DomainError
from checkout_app.entrypoints.http.errors import PROBLEMS


def _all_subclasses(cls: type) -> set[type]:
    direct: set[type] = set(cls.__subclasses__())
    return direct.union(*(_all_subclasses(sub) for sub in direct))


def test_every_domain_and_application_error_has_http_problem() -> None:
    missing = (_all_subclasses(DomainError) | _all_subclasses(ApplicationError)) - PROBLEMS.keys()
    assert not missing, missing
