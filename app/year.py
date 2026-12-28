"""Build a new annual layout only on storage already tied to this installation."""
from threading import Lock

_lock = Lock()


def prepare_year(root, year):
    from app.storage import REQUIRED, safe_path, verify_identity, verify_template, fail
    if not isinstance(year, int) or not 1900 <= year <= 9999:
        fail("Invalid evidence year")
    with _lock:
        verify_identity(root)
        annual = safe_path(root, f"{year} Evidence Files")
        template = safe_path(annual, "a_1_template")
        if not annual.exists():
            annual.mkdir(mode=0o700)
            template.mkdir(mode=0o700)
            for part in REQUIRED:
                safe_path(template, part).mkdir(mode=0o700, parents=True, exist_ok=True)
        verify_template(template)
        verify_identity(root)
    return template
