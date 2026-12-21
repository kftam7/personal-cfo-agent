from core.uploads import safe_upload_name


def test_upload_name_keeps_basename_only():
    assert safe_upload_name("../../etc/passwd.csv") == "passwd.csv"


def test_upload_name_rejects_unknown_type():
    try:
        safe_upload_name("notes.txt")
    except ValueError:
        return
    raise AssertionError("txt uploads should be rejected")
