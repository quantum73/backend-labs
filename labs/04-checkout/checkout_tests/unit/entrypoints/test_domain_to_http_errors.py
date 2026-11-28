from checkout_app.domain.errors import DomainError
from checkout_app.entrypoints.http.errors import DOMAIN_PROBLEMS


def _all_subclasses(cls: type) -> set[type]:
    direct: set[type] = set(cls.__subclasses__())
    return direct.union(*(_all_subclasses(sub) for sub in direct))


def test_every_domain_error_has_http_problem() -> None:
    missing = _all_subclasses(DomainError) - DOMAIN_PROBLEMS.keys()
    assert not missing, missing
