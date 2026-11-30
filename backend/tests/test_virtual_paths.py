from app.paths import normalize_virtual_path


def test_virtual_paths_use_slashes_on_every_platform():
    assert normalize_virtual_path(r"src\logic.py") == "src/logic.py"
    assert normalize_virtual_path("src//logic.py") == "src/logic.py"


def test_virtual_paths_fold_redundant_segments_and_trailing_slashes():
    # "." segments fold away instead of becoming an opaque key that can never
    # match the canonical key written at upload time.
    assert normalize_virtual_path("src/./logic.py") == "src/logic.py"
    assert normalize_virtual_path("src/logic.py/") == "src/logic.py"
    # A literal "..foo" filename is not a traversal segment and stays valid.
    assert normalize_virtual_path("..foo") == "..foo"


def test_virtual_paths_reject_absolute_and_traversal_paths():
    for path in ("../secret", "src/../../secret", "/etc/passwd", r"C:\secret.py", r"\\server\share"):
        assert normalize_virtual_path(path) is None


def test_virtual_paths_reject_dot_only_nul_control_and_empty_input():
    for path in ("", ".", "..", "./", ".\\", "\x00", "src/\x00x.py", "a\x1b.py"):
        assert normalize_virtual_path(path) is None
